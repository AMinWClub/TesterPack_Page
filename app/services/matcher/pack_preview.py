"""Read-only preview API; never accepts a client-supplied profile or pack."""
from typing import Annotated
import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints
from pymongo.errors import PyMongoError

from app.selection_security import PRIVATE_HEADERS
from app.services.questionnaire.bank import QuestionnaireError
from app.services.questionnaire.mapping import build_profile, load_mapping
from app.catalog_preview import preview_bank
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


@router.post("/match")
async def preview_match(payload: PreviewRequest, request: Request):
    try:
        profile = profile_for(payload)
    except QuestionnaireError:
        raise HTTPException(422, "پاسخ‌ها یا سؤال‌ها معتبر نیستند.", headers=PRIVATE_HEADERS) from None
    try:
        data = load_packs()
        features = await request.app.state.pack_catalog.get()
        result = match(profile, data, features)
    except (PyMongoError, PackDataError, OSError, KeyError, ValueError):
        logger.exception("Pack preview unavailable")
        raise HTTPException(503, "دریافت نتیجه موقتاً ممکن نیست؛ دوباره تلاش کنید.", headers=PRIVATE_HEADERS) from None
    return JSONResponse({"profile": profile, **result}, headers=PRIVATE_HEADERS)
