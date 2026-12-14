"""Immutable default pack snapshots, and repair against a single live stock pool."""
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import re

from pymongo import ReadPreference
from pymongo.errors import DuplicateKeyError
from pymongo.write_concern import WriteConcern

from .auto_tester import AutoSelectionError, CONVERSION, REPEAT, TARGETS, load_catalog

COLLECTION = "tester_default_packs"
ACTIVE_INDEX = [("effective_from", -1), ("version", -1)]
PACK_ID = re.compile(r"[A-Za-z0-9_-]{1,48}")


def require(condition):
    if not condition:
        raise AutoSelectionError("invalid_default_pack")


def validate(doc, catalog, *, stored=False):
    """Reject the entire snapshot on any invalid pack, even for another gender."""
    keys = {"version", "effective_from", "packs"}
    if stored:
        keys.update(("_id", "created_at"))
    require(isinstance(doc, dict) and set(doc) == keys)
    require(isinstance(doc["version"], int) and not isinstance(doc["version"], bool)
            and 0 < doc["version"] < 2**63)
    require(isinstance(doc["effective_from"], datetime))
    if stored:
        require(isinstance(doc["created_at"], datetime))
    require(isinstance(doc["packs"], list))
    ids = set()
    genders = set()
    for pack in doc["packs"]:
        require(isinstance(pack, dict) and set(pack) == {"pack_id", "gender", "strategy", "items"})
        key, gender, strategy = pack["pack_id"], pack["gender"], pack["strategy"]
        require(isinstance(key, str) and PACK_ID.fullmatch(key) and key not in ids)
        require(isinstance(gender, str) and gender in TARGETS and strategy in ("commercial", "olfactory"))
        ids.add(key)
        genders.add(gender)
        require(isinstance(pack["items"], list) and len(pack["items"]) == 10)
        seen = set()
        for item in pack["items"]:
            require(isinstance(item, dict) and isinstance(item.get("pid"), str))
            p = catalog.canonical(item["pid"])
            require(item["pid"].isdigit() and p in catalog.index and p not in seen)
            seen.add(p)
            if strategy == "commercial":
                require(set(item) == {"pid", "role"} and item["role"] in (CONVERSION, REPEAT))
            else:
                require(set(item) == {"pid"})
        require(Counter(catalog.gender[p] for p in seen) == Counter(TARGETS[gender]))
    require(genders == set(TARGETS))
    if doc["version"] == 1:
        require(len(doc["packs"]) == 3)
        for pack in doc["packs"]:
            require(pack["strategy"] == "commercial"
                    and all(i["role"] == CONVERSION for i in pack["items"]))
    return doc


def read_seed(path):
    doc = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    require(isinstance(doc, dict) and isinstance(doc.get("effective_from"), str))
    try:
        date = datetime.fromisoformat(doc["effective_from"].replace("Z", "+00:00"))
    except ValueError:
        raise AutoSelectionError("invalid_default_pack") from None
    require(date.tzinfo is not None and date.microsecond % 1000 == 0)
    doc["effective_from"] = date.astimezone(timezone.utc)
    return validate(doc, load_catalog())


async def publish(db, doc):
    validate(doc, load_catalog())
    collection = db[COLLECTION].with_options(read_preference=ReadPreference.PRIMARY,
                                             write_concern=WriteConcern(w="majority"))
    await collection.create_index("version", unique=True, name="default_pack_version_unique")
    await collection.create_index(ACTIVE_INDEX, name="default_pack_effective")
    try:
        await collection.insert_one({**doc, "created_at": datetime.now(timezone.utc)})
    except DuplicateKeyError:
        existing = await collection.find_one({"version": doc["version"]})
        validate(existing, load_catalog(), stored=True)
        if any(existing[k] != v for k, v in doc.items()):
            raise AutoSelectionError("default_pack_version_conflict") from None
        return False
    return True


async def effective(db):
    collection = db[COLLECTION].with_options(read_preference=ReadPreference.PRIMARY)
    doc = await collection.find_one(
        {"$expr": {"$lte": ["$effective_from", "$$NOW"]}}, sort=ACTIVE_INDEX)
    if doc is None:
        raise AutoSelectionError("default_pack_unavailable")
    return validate(doc, load_catalog(), stored=True)


def replacement(catalog, candidates, original, role):
    if not candidates:
        raise AutoSelectionError("default_pack_insufficient_stock")
    if role:
        for category in (role, REPEAT if role == CONVERSION else CONVERSION):
            ranked = [(entry.get("source_rank", entry["rank"]), p) for p in candidates
                      if (entry := catalog.commercial.get(p, {}).get(category))]
            if ranked:
                return min(ranked)[1], category
    return min(candidates, key=lambda p: (catalog.distance(original, p), -catalog.score(p), p)), "olfactory"


def allocate(doc, catalog, stock, gender, excluded, seed):
    """Reserve every valid item before filling slots. Stock is canonical and history-filtered."""
    available = set(stock).difference(excluded)
    packs = [pack for pack in doc["packs"] if pack["gender"] == gender]
    random.Random(str(seed)).shuffle(packs)
    # Validated packs all have the same strict gender counts and unique identities.
    # After reservation any missing slot can use every remaining scent of its gender.
    pack = min(packs, key=lambda x: sum(catalog.canonical(i["pid"]) not in available for i in x["items"]))
    chosen = [catalog.canonical(item["pid"]) for item in pack["items"]]
    remaining = available.difference(chosen)
    changes = []
    for i, original in enumerate(chosen):
        if original in available:
            continue
        candidates = [p for p in remaining if catalog.gender[p] == catalog.gender[original]]
        item = pack["items"][i]
        pid, method = replacement(catalog, candidates, original, item.get("role"))
        remaining.remove(pid)
        chosen[i] = pid
        changes.append({"original_pid": item["pid"], "replacement_pid": pid,
                        "reason": excluded.get(original, "out_of_stock_or_ineligible"), "method": method})
    return chosen, {"pack_version": doc["version"], "pack_id": pack["pack_id"],
                    "pack_strategy": pack["strategy"], "replacements": changes}
