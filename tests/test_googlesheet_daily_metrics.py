"""Daily customers and order counts share exactly the existing sales attribution."""
from datetime import date

import pytest
from bson.decimal128 import Decimal128

from app.googlesheetapi.repository import (
    build_pipeline, daily_metrics_by_row, normalize_customer_phone,
)
from app.googlesheetapi.schemas import RowFilter

START = date(2026, 11, 16)
END = date(2026, 11, 17)


class FakeCollection:
    def __init__(self, groups):
        self.groups = groups
        self.calls = []

    def aggregate(self, pipeline, **kwargs):
        self.calls.append((pipeline, kwargs))
        return iter(self.groups)


def group(day, source, medium, campaign, discount, phone, total, count=1):
    return {
        "_id": {"day": day, "source": source, "medium": medium,
                "campaign": campaign, "discount_code": discount, "phone": phone},
        "total": Decimal128(str(total)), "order_count": count,
        "bad_total_count": 0, "bad_date_count": 0,
    }


def test_pipeline_counts_documents_and_groups_by_phone():
    pipeline = build_pipeline(START, END)
    assert pipeline[0]["$match"]["state"] == {"$ne": "cancelled"}
    assert "status" not in pipeline[0]["$match"]
    assert pipeline[2]["$group"]["_id"]["phone"] == "$phone"
    assert pipeline[2]["$group"]["order_count"] == {"$sum": 1}
    assert pipeline[2]["$group"]["_id"]["day"]["$dateToString"]["timezone"] == "Asia/Tehran"


@pytest.mark.parametrize("value", ["09120000000", "+98 912-000-0000", "00989120000000",
                                   "989120000000", "۰۹۱۲۰۰۰۰۰۰۰", 9120000000])
def test_phone_formats(value):
    assert normalize_customer_phone(value) == "09120000000"


@pytest.mark.parametrize("value", [None, "", "0", "hello09120000000", "02112345678", True])
def test_invalid_phones_are_not_counted_as_customers(value):
    assert normalize_customer_phone(value) is None


def test_three_metrics_share_or_union_and_customer_dedup_across_buckets():
    c = FakeCollection([
        group("2026-11-16", "BALE", "Daily", "bf", "KONJED", "09120000000", 300, 2),
        group("2026-11-16", "bale", "other", "bf", None, "+989120000000", 100),
        group("2026-11-16", "unrelated", None, None, "hello-konjed", "۰۹۱۲۰۰۰۰۰۰۰", 200),
        group("2026-11-16", "bale", None, None, None, "09130000000", 400),
        group("2026-11-16", "bale", None, None, None, None, 500),
        group("2026-11-16", "unrelated", None, None, None, "09140000000", 999),
        group("2026-11-17", "bale", "daily", "bf", "konjed", "09120000000", 70),
    ])
    rows = [RowFilter(row=2, source="bale", discount_code="konjed"),
            RowFilter(row=3, source="bale", campaign="bf"),
            RowFilter(row=4, source="no-match"),
            RowFilter(row=5, source="bale", medium="daily", campaign="bf")]
    result = daily_metrics_by_row(c, rows, START, END, 60000)
    assert result[2].totals == ["1500", "70"]
    assert result[2].order_counts == [6, 1]
    assert result[2].unique_customers == [2, 1]
    assert result[3].totals == ["400", "70"]
    assert result[3].order_counts == [3, 1]
    assert result[3].unique_customers == [1, 1]
    assert result[4].totals == ["0", "0"]
    assert result[4].order_counts == result[4].unique_customers == [0, 0]
    assert result[5].order_counts == [2, 1]
    assert result[5].unique_customers == [1, 1]
    assert len(c.calls) == 1
    assert "phone" not in result[2].model_dump()


def test_missing_order_count_fails_instead_of_silently_reporting_zero():
    bucket = group("2026-11-16", "bale", None, None, None, None, 100)
    del bucket["order_count"]
    with pytest.raises(ValueError, match="order count"):
        daily_metrics_by_row(FakeCollection([bucket]), [RowFilter(row=2, source="bale")], START, END, 60000)
