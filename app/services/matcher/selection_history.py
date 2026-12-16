"""Token-scoped exclusions for customer and questionnaire-matcher selection.

The order collection is supplied by the existing token lookup. Do not query or
cache a customer's history globally, or expose order rows/names to the browser.
"""
from collections import defaultdict
from functools import lru_cache
import json
import logging

from pymongo import ReadPreference
from pymongo.errors import PyMongoError

from app.services.auto_tester import DATA, cancelled, normalized_name
from app.services.matcher.history import clean_pid
from app.services.matcher import pack_matching
from app.services.sms.faraz import normalize_recipient, SmsValidationError

logger = logging.getLogger(__name__)
HISTORY_FIELDS = {"_id": 0, "phone": 1, "state": 1, "status": 1,
                  "product_id": 1, "product_name": 1, "recommended_products": 1}
NAME_FIELDS = {"_id": 0, "pid": 1, "name": 1, "label": 1}


def values(raw):
    return raw if isinstance(raw, list) else [raw]


@lru_cache(maxsize=1)
def known_aliases():
    # The manual flow needs the alias metadata, not the olfactory matrix.
    return json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))["aliases"]


def history_phone(raw):
    if not isinstance(raw, str):
        raise SmsValidationError("Invalid historical phone")
    value = raw.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789"))
    value = value.replace(" ", "").replace("-", "")
    if value.startswith("0098"):
        value = "+98" + value[4:]
    elif len(value) == 10 and value.startswith("9"):
        value = "0" + value
    return normalize_recipient(value)


def phone_keys(raw):
    local = history_phone(raw)
    variants = [local, local[1:], "98" + local[1:], "+98" + local[1:], "0098" + local[1:]]
    return list(dict.fromkeys([raw, *variants, *[
        v.translate(str.maketrans("0123456789", digits))
        for v in variants for digits in ("۰۱۲۳۴۵۶۷۸۹", "٠١٢٣٤٥٦٧٨٩")
    ]]))


def add_evidence(row, pids, names, *, testers=False):
    pids.update(pid for raw in values(row.get("product_id")) if (pid := clean_pid(raw)))
    fields = ("product_name", "recommended_products") if testers else ("product_name",)
    for key in fields:
        names.update(name for raw in values(row.get(key)) if (name := normalized_name(raw)))


def expand_identities(pids, names, products, packs, aliases):
    """Keep physical PIDs as well as canonical ones, including outside the matrix.

    Ambiguous exact normalized names conservatively block every matching PID.
    Never use a substring/fuzzy match to infer a prior purchase.
    """
    related = defaultdict(set)
    by_name = defaultdict(set)

    def connect(left, right):
        a, b = clean_pid(left), clean_pid(right)
        if a and b and a != b:
            related[a].add(b)
            related[b].add(a)

    for row in products:
        pid = clean_pid(row.get("pid"))
        if pid:
            for field in ("name", "label"):
                if name := normalized_name(row.get(field)):
                    by_name[name].add(pid)
    for group in by_name.values():
        first = next(iter(group))
        for pid in group:
            connect(first, pid)
    for alias, canonical in aliases.items():
        connect(alias, canonical)
    for pack in packs:
        for slot in pack["slots"]:
            connect(slot["pid"], slot["canonical_pid"])

    blocked = set(pids)
    for name in names:
        blocked.update(by_name.get(name, ()))
    # Transitive closure across both name and canonical/physical mappings.
    pending = list(blocked)
    while pending:
        pid = pending.pop()
        extra = related[pid] - blocked
        blocked.update(extra)
        pending.extend(extra)
    return blocked, sum(name not in by_name for name in names)


async def excluded_pids(db, orders, current, *, packs=None):
    """All known purchases and assigned testers, not a time-limited profile.

    Like the automatic allocator, exclude non-cancelled legacy orders even
    when date_paid is missing, to avoid sending a known scent again. Include
    the current order's purchases, not its current recommendation field.
    """
    phone = history_phone(current["phone"])
    pids, names = set(), set()
    add_evidence(current, pids, names)
    primary = orders.with_options(read_preference=ReadPreference.PRIMARY)
    async for row in primary.find({"phone": {"$in": phone_keys(current["phone"])},
                                   "_id": {"$ne": current["_id"]}}, HISTORY_FIELDS):
        try:
            if history_phone(row.get("phone")) != phone or cancelled(row):
                continue
        except SmsValidationError:
            continue
        add_evidence(row, pids, names, testers=True)
    if not pids and not names:
        return set()

    # Name resolution includes out-of-stock and older catalog records. The
    # primary catalog read is mandatory; the legacy collection is supplementary.
    products = [row async for row in db["products_api"].with_options(
        read_preference=ReadPreference.PRIMARY).find({}, NAME_FIELDS)]
    try:
        products += [row async for row in db["products"].with_options(
            read_preference=ReadPreference.PRIMARY).find({}, NAME_FIELDS)]
    except PyMongoError as error:
        logger.warning("Selection legacy mapping unavailable error_type=%s", type(error).__name__)
    if packs is None:
        packs = pack_matching.load_packs()["packs"]
    blocked, unresolved = expand_identities(pids, names, products, packs, known_aliases())
    if unresolved:
        logger.info("Selection history names unresolved count=%d", unresolved)
    return blocked
