"""Async MongoDB persistence. Call only after the existing link/eligibility checks."""
import asyncio
from datetime import datetime, timezone
from copy import deepcopy

from bson import ObjectId
from pymongo import ASCENDING, DESCENDING
from pymongo.errors import DuplicateKeyError
from pymongo.read_concern import ReadConcern
from pymongo.read_preferences import ReadPreference
from pymongo.write_concern import WriteConcern

from .bank import GENDER_ID, VERSION, QuestionnaireError, ScheduleCache, fingerprint, positive_int

from .anchors import schedule_for
from .mapping import MAPPING_VERSIONS

BANKS = "tester_questions"
ASSIGNMENTS = "tester_questionnaire_assignments"
SEQUENCE_INDEX = "questionnaire_version_sequence_unique"
MAX_ATTEMPTS = 40
_schedule_cache = ScheduleCache()


def collections(db):
    opts = {"write_concern": WriteConcern(w="majority"), "read_concern": ReadConcern("majority"),
            "read_preference": ReadPreference.PRIMARY}
    return db[BANKS].with_options(**opts), db[ASSIGNMENTS].with_options(**opts)


async def import_bank(db, rows, version=VERSION):
    """Publish an immutable complete bank with one atomic insert, after indexes exist."""
    if not positive_int(version):
        raise QuestionnaireError("Version must be a positive integer")
    schedule = schedule_for(rows, version)
    digest = fingerprint(schedule.rows)
    banks, assignments = collections(db)
    await assignments.create_index([("questionnaire_version", ASCENDING), ("sequence", ASCENDING)],
                                   unique=True, name=SEQUENCE_INDEX)
    document = {"_id": version, "questions": schedule.rows, "sha256": digest,
                "created_at": datetime.now(timezone.utc)}
    try:
        await banks.insert_one(document)
        created = True
    except DuplicateKeyError:
        existing = await banks.find_one({"_id": version})
        if not existing or existing.get("sha256") != digest or fingerprint(existing.get("questions")) != digest:
            raise QuestionnaireError("Bank version already exists with different content; use a new version") from None
        created = False
    return {"version": version, "questions": len(schedule.rows), "created": created, "sha256": digest}


async def load_schedule(banks, version):
    doc = await banks.find_one({"_id": version})
    if doc is None:
        raise QuestionnaireError(f"Bank version {version} has not been imported")
    schedule = schedule_for(doc.get("questions"), version)
    if fingerprint(schedule.rows) != doc.get("sha256"):
        raise QuestionnaireError(f"Bank version {version} failed integrity validation")
    return schedule


async def resolve(db, banks, assignment, schedule=None):
    if schedule is None:
        schedule = await _schedule_cache.get(db, assignment["questionnaire_version"],
                                             lambda version: load_schedule(banks, version))
    ids = assignment.get("question_ids")
    if ids != schedule.question_ids(assignment.get("sequence")):
        raise QuestionnaireError("Stored assignment is inconsistent with its immutable bank")
    return {"order_id": assignment["_id"], "questionnaire_version": assignment["questionnaire_version"],
            "sequence": assignment["sequence"], "question_ids": ids, "created_at": assignment["created_at"],
            "questions": deepcopy([schedule.by_id[qid] for qid in ids])}


async def get_assignment(db, order_id):
    """Read an existing assignment without consuming a new sequence."""
    banks, assignments = collections(db)
    existing = await assignments.find_one({"_id": order_id})
    if existing is None:
        raise QuestionnaireError("Stored questionnaire assignment is missing")
    return await resolve(db, banks, existing)


async def get_or_assign(db, order_id, version=None):
    """Allocate once per order. This is an internal service, NOT an auth boundary.

    No separate counter: a single insert claims the next sequence AND the order.
    Concurrent collisions retry against the latest committed tail, with bounded waits.
    Never delete assignment rows or reset a live version's sequence.
    """
    if not isinstance(order_id, ObjectId) or (version is not None and not positive_int(version)):
        raise QuestionnaireError("Expected an order ObjectId and positive bank version")
    banks, assignments = collections(db)
    existing = await assignments.find_one({"_id": order_id})
    if existing is not None:
        return await resolve(db, banks, existing)
    if version is None:
        # Publishing a new bank activates it only for orders without an assignment.
        published = await banks.find_one({"_id": {"$in": list(MAPPING_VERSIONS)}}, {"_id": 1},
                                         sort=[("_id", DESCENDING)])
        if published is None:
            raise QuestionnaireError("No supported anchored bank has been imported")
        version = published["_id"]
    schedule = await load_schedule(banks, version)
    # Fail closed if an operator removed the critical uniqueness constraint.
    index = (await assignments.index_information()).get(SEQUENCE_INDEX, {})
    if not index.get("unique") or index.get("key") != [("questionnaire_version", 1), ("sequence", 1)] or index.get("sparse") or "partialFilterExpression" in index:
        raise QuestionnaireError("Required allocation index is missing or invalid; run import first")
    for attempt in range(MAX_ATTEMPTS):
        tail = await assignments.find_one({"questionnaire_version": version}, {"sequence": 1, "_id": 0},
                                          sort=[("sequence", DESCENDING)], hint=SEQUENCE_INDEX)
        sequence = 1 if tail is None else tail["sequence"] + 1
        document = {"_id": order_id, "questionnaire_version": version, "sequence": sequence,
                    "question_ids": schedule.question_ids(sequence), "created_at": datetime.now(timezone.utc)}
        try:
            await assignments.insert_one(document)
        except DuplicateKeyError:
            existing = await assignments.find_one({"_id": order_id})
            if existing is not None:
                return await resolve(db, banks, existing)
            await asyncio.sleep(min(0.002 * (attempt + 1), 0.05))
            continue
        return await resolve(db, banks, document, schedule)
    raise QuestionnaireError("Allocation contention limit reached; retry the request")


async def distribution(db, version=VERSION, since=None):
    """Read-only allocation counts, including never-assigned questions (zero)."""
    banks, assignments = collections(db)
    schedule = await load_schedule(banks, version)
    match = {"questionnaire_version": version}
    if since is not None:
        match["created_at"] = {"$gte": since}
    cursor = await assignments.aggregate([{"$match": match}, {"$unwind": "$question_ids"},
        {"$group": {"_id": "$question_ids", "count": {"$sum": 1}}}])
    counts = {row["_id"]: row["count"] async for row in cursor}
    return {"version": version, "forms": counts.get(GENDER_ID, 0), "sections": [
        {"section": section, "assigned": sum(counts.get(q["question_id"], 0) for q in schedule.rows if q["section"] == section),
         "questions": [{"question_id": q["question_id"], "assigned": counts.get(q["question_id"], 0)}
                       for q in schedule.rows if q["section"] == section]}
        for section in dict.fromkeys(q["section"] for q in schedule.rows)]}
