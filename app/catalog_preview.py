"""Render the shared catalog design for preview and token-based selections."""
import json
from functools import lru_cache
from pathlib import Path

from app.services.questionnaire.bank import read_bank
from app.services.questionnaire.anchors import AnchorSchedule
from app.services.questionnaire.flow_rules import split_capacity

TEMPLATE = Path(__file__).resolve().parent / "templates" / "catalog_preview.html"
FARSI_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


@lru_cache(maxsize=1)
def preview_bank():
    return AnchorSchedule(read_bank())


def random_questions():
    schedule = preview_bank()
    return [schedule.by_id[qid] for qid in schedule.random_ids()]


def render_preview(count, *, production=False):
    # Escape markup delimiters even inside inert application/json script content.
    questions = json.dumps([] if production else random_questions(), ensure_ascii=False, separators=(",", ":"))
    questions = questions.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    customer_count, matcher_count = split_capacity(count)
    return (TEMPLATE.read_text(encoding="utf-8")
            .replace("__CUSTOMER_COUNT__", str(customer_count))
            .replace("__CUSTOMER_COUNT_FA__", str(customer_count).translate(FARSI_DIGITS))
            .replace("__MATCHER_COUNT_FA__", str(matcher_count).translate(FARSI_DIGITS))
            .replace("__INTRO_MATCHER_HIDDEN__", "" if matcher_count else "hidden")
            .replace("__INTRO_CUSTOMER_UNIT__", "تاشو" if matcher_count else "عطر رو")
            .replace("__TOTAL_COUNT_FA__", str(count).translate(FARSI_DIGITS))
            .replace("__SELECTION_MODE__", "production" if production else "preview")
            .replace("__LINK_LABEL__", "لینک اختصاصی شما" if production else "پیش‌نمایش کاتالوگ")
            .replace("__ORDER_TITLE__", "اطلاعات سفارش" if production else "اطلاعات پک تستر (آزمایشی)")
            .replace("__PREVIEW_ONLY__", "hidden" if production else "")
            .replace("__PREVIEW_QUESTIONS__", questions))
