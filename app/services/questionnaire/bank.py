"""Validate and deterministically schedule a versioned questionnaire bank."""
import hashlib
import json
from collections import Counter, OrderedDict
from pathlib import Path
from time import monotonic

DATA_DIR = Path(__file__).resolve().parents[3] / "data"
LEGACY_BANK = DATA_DIR / "sorrad_selected_questions.json"
V3_BANK = DATA_DIR / "sorrad_selected_questions_v3.json"
VERSION = 4
BANK_PATHS = {
    1: LEGACY_BANK,
    2: DATA_DIR / "sorrad_selected_questions_v2.json",
    3: V3_BANK,
    4: V3_BANK,
}
DEFAULT_BANK = BANK_PATHS[VERSION]
GENDER_ID = 131
SECTIONS = (
    "personality", "visual_preferences", "desired_identity", "sensory_preferences",
    "lifestyle", "fragrance_behavior", "olfactory_preferences",
)


class QuestionnaireError(ValueError):
    pass


def positive_int(value):
    return type(value) is int and value > 0


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def validate_bank(rows):
    if not isinstance(rows, list) or not rows:
        raise QuestionnaireError("Question bank must be a nonempty JSON array")
    ids, orders, source_ids, sections = set(), set(), set(), Counter()
    for row in rows:
        if not isinstance(row, dict):
            raise QuestionnaireError("Each question must be an object")
        for field, seen in (("question_id", ids), ("order", orders), ("source_question_id", source_ids)):
            value = row.get(field)
            if not (nonempty(value) if field == "source_question_id" else positive_int(value)) or value in seen:
                raise QuestionnaireError(f"Invalid or duplicate {field}: {value!r}")
            seen.add(value)
        section = row.get("section")
        if section not in ("personal_info", *SECTIONS):
            raise QuestionnaireError(f"Unknown section: {section!r}")
        sections[section] += 1
        if row.get("type") != "single_choice" or not all(nonempty(row.get(k)) for k in ("topic", "question")):
            raise QuestionnaireError(f"Invalid question {row['question_id']}")
        options = row.get("options")
        if not isinstance(options, list) or len(options) < 2:
            raise QuestionnaireError("Each question needs at least two options")
        values = set()
        for option in options:
            if not isinstance(option, dict) or not all(nonempty(option.get(k)) for k in ("value", "label")) or option["value"] in values:
                raise QuestionnaireError(f"Invalid or duplicate option in {row['question_id']}")
            values.add(option["value"])
        if row['question_id'] == GENDER_ID and (section != "personal_info" or row["topic"] != "fragrance_gender" or row["order"] != 1):
            raise QuestionnaireError("Question 131 must be the first fragrance_gender question")
    if GENDER_ID not in ids or sections["personal_info"] != 1 or any(not sections[s] for s in SECTIONS):
        raise QuestionnaireError("Bank requires question 131 and all seven optional sections")
    return sorted(rows, key=lambda q: q["order"])


def fingerprint(rows):
    raw = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def read_bank(path=DEFAULT_BANK):
    return validate_bank(json.loads(Path(path).read_text(encoding="utf-8-sig")))


class Schedule:
    def __init__(self, rows):
        self.rows = validate_bank(rows)
        self.groups = {s: [q["question_id"] for q in self.rows if q["section"] == s] for s in SECTIONS}
        self.by_id = {q["question_id"]: q for q in self.rows}

    @staticmethod
    def included(block, offset, section):
        # Rotate the excluded pair. Each 7-form block uses each section 5 times;
        # offsets 1, 2, 3 cover all 21 distinct excluded pairs in 21 forms.
        distance = 1 + block % 3
        return section not in (offset, (offset + distance) % 7)

    def question_ids(self, sequence):
        """1-based allocation sequence. O(7*7), independent of historic volume."""
        if not positive_int(sequence):
            raise QuestionnaireError("Sequence must be a positive integer")
        block, offset = divmod(sequence - 1, 7)
        result = [GENDER_ID]
        for section, name in enumerate(SECTIONS):
            if self.included(block, offset, section):
                prior = 5 * block + sum(self.included(block, i, section) for i in range(offset))
                group = self.groups[name]
                result.append(group[prior % len(group)])
        return result


class ScheduleCache:
    """Bounded process-local cache of validated immutable bank versions.

    Identity-scoped to the database object; never share across databases or
    clients. Concurrent cold misses may independently load the same bank.
    Failed loads are never cached; expiry always requires a successful read.
    """
    def __init__(self, ttl=300, max_entries=16):
        self.ttl = ttl
        self.max_entries = max_entries
        self.entries = OrderedDict()

    async def get(self, db, version, load):
        key = (id(db), version)
        entry = self.entries.get(key)
        if entry is not None:
            owner, expires, schedule = entry
            if owner is db and monotonic() < expires:
                self.entries.move_to_end(key)
                return schedule
            self.entries.pop(key, None)
        schedule = await load(version)
        # Keep a bounded strong identity reference to prevent id reuse.
        self.entries[key] = (db, monotonic() + self.ttl, schedule)
        self.entries.move_to_end(key)
        while len(self.entries) > self.max_entries:
            self.entries.popitem(last=False)
        return schedule
