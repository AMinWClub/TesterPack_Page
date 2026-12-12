"""Read-only preview API; never accepts a client-supplied profile or pack."""
from typing import Annotated
import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints
from pymongo.errors import PyMongoError

from app.catalog import eligible_products
from app.selection_config import TESTER_SELECTION_COUNT
from app.selection_security import PRIVATE_HEADERS
from app.services.questionnaire.bank import QuestionnaireError
from app.services.questionnaire.flow_rules import split_capacity
from app.services.questionnaire.mapping import build_profile, load_mapping
from app.catalog_preview import preview_bank
from . import pack_allocation
from .pack_matching import match, load_packs, PackDataError

router = APIRouter(prefix="/api/tester/preview", tags=["pack preview"])
logger = logging.getLogger(__name__)


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question_ids: list[StrictInt] = Field(min_length=6, max_length=6)
    answers: dict[Annotated[str, StringConstraints(max_length=8)],
                  Annotated[str, StringConstraints(max_length=80)]] = Field(min_length=6, max_length=6)


def profile_for(payload):
    schedule = preview_bank()
    try:
        questions = [schedule.by_id[qid] for qid in payload.question_ids]
    except KeyError as exc:
        raise QuestionnaireError("Unknown question") from exc
    # Enforce the existing controlled-random policy, not merely six unique sections.
    policy = load_mapping()["selection_policy"]
    ids = set(payload.question_ids[1:])
    if not ids.intersection(policy["anchor_1"]["question_ids"]) or not any(
            ids.intersection(group) for group in policy["anchor_2"]["eligible_question_ids_by_section"].values()):
        raise QuestionnaireError("Missing anchor questions")
    return build_profile(questions, payload.answers)


def validated_profile(payload):
    try:
        return profile_for(payload)
    except QuestionnaireError:
        raise HTTPException(422, "پاسخ‌ها یا سؤال‌ها معتبر نیستند.", headers=PRIVATE_HEADERS) from None


@router.post("/match")
async def preview_match(payload: PreviewRequest, request: Request):
    profile = validated_profile(payload)
    try:
        data = load_packs()
        features = await request.app.state.pack_catalog.get()
        result = match(profile, data, features)
    except (PyMongoError, PackDataError, OSError, KeyError, ValueError):
        logger.exception("Pack preview unavailable")
        raise HTTPException(503, "دریافت نتیجه موقتاً ممکن نیست؛ دوباره تلاش کنید.", headers=PRIVATE_HEADERS) from None
    return JSONResponse({"profile": profile, **result}, headers=PRIVATE_HEADERS)


@router.post("/allocation")
async def preview_allocation(payload: PreviewRequest, request: Request):
    profile = validated_profile(payload)
    _, capacity = split_capacity(TESTER_SELECTION_COUNT)
    if not capacity:
        return JSONResponse({"selected_pids": [], "excluded_alias_pids": []}, headers=PRIVATE_HEADERS)
    try:
        data = load_packs()
        features = await request.app.state.pack_catalog.get()
        result = match(profile, data, features, include_scores=True)
        allowed = profile["filters"]["allowed_pack_genders"]
        packs = [pack for pack in data["packs"] if pack["gender"] in allowed]
        rows = await eligible_products(request.app.state.db, pids=pack_allocation.pack_candidate_pids(packs))
        _, _, slots = pack_allocation.allocate_ranked(result, packs, capacity, pack_allocation.available_pack_pids(rows), allowed)
    except pack_allocation.AllocationUnavailable:
        raise HTTPException(503, {"code": "pack_unavailable", "message": "موجودی پک مناسب کافی نیست. دوباره تلاش کن."},
                            headers=PRIVATE_HEADERS) from None
    except (PyMongoError, PackDataError, OSError, KeyError, ValueError):
        logger.exception("Preview allocation unavailable")
        raise HTTPException(503, "آماده‌سازی پک موقتاً ممکن نیست. دوباره تلاش کن.", headers=PRIVATE_HEADERS) from None
    return JSONResponse({
        "selected_pids": [slot["pid"] for slot in slots],
        "excluded_alias_pids": pack_allocation.excluded_alias_pids(data["packs"], slots),
    }, headers=PRIVATE_HEADERS)
