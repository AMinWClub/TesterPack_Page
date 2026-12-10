"""Read-only UI preview: independent of order tokens and persisted questionnaires."""
import json
from functools import lru_cache
from pathlib import Path
from random import choice, sample

from app.services.questionnaire.bank import GENDER_ID, SECTIONS, read_bank
from app.services.questionnaire.flow_rules import split_capacity

TEMPLATE = Path(__file__).resolve().parent / "templates" / "catalog_preview.html"
FARSI_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


@lru_cache(maxsize=1)
def preview_bank():
    return read_bank()


def random_questions():
    bank = preview_bank()
    groups = {section: [q for q in bank if q["section"] == section] for section in SECTIONS}
    gender = next(q for q in bank if q["question_id"] == GENDER_ID)
    return [gender, *(choice(groups[section]) for section in sample(SECTIONS, 5))]


def render_preview(count):
    # Escape markup delimiters even inside inert application/json script content.
    questions = json.dumps(random_questions(), ensure_ascii=False, separators=(",", ":"))
    questions = questions.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    customer_count, _ = split_capacity(count)
    return (TEMPLATE.read_text(encoding="utf-8")
            .replace("__CUSTOMER_COUNT__", str(customer_count))
            .replace("__CUSTOMER_COUNT_FA__", str(customer_count).translate(FARSI_DIGITS))
            .replace("__TOTAL_COUNT_FA__", str(count).translate(FARSI_DIGITS))
            .replace("__PREVIEW_QUESTIONS__", questions))
