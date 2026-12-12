"""Isolated browser/manual flow. Never use production orders or send SMS.

Run: python -m tests.selection_preview --port 8789
Test-only links are written to ignored test-artifacts/selection-preview.json.
The owned temporary database is dropped on graceful shutdown.
"""

import argparse
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pymongo import AsyncMongoClient

from app.catalog import CatalogCache, router as catalog_router
from app.config import MONGODB_DB_NAME, MONGODB_TIMEOUT_MS, MONGODB_URI
from app import selection_config
from app.selection_config import TESTER_SELECTION_COUNT
from app.main import FRONTEND, catalog_preview, frontend, health, selection_frontend
from app.selections import router as selection_router
from app.selection_security import SelectionSecurity
from app.services.matcher.pack_catalog import PackCatalog
from app.services.matcher.pack_matching import load_packs
from app.services.matcher.pack_preview import router as pack_preview_router
from app.services.questionnaire.bank import read_bank
from app.services.questionnaire.repository import import_bank
from app.workers import tester_sms as worker
from tests.test_questionnaire_flow_integration import seed_pack_stock
from tests.test_selections import order, settings

ALIAS_PID = "7608"


@asynccontextmanager
async def lifespan(app):
    name = "tester_selection_preview_" + uuid4().hex
    assert name != MONGODB_DB_NAME and name.startswith("tester_selection_preview_")
    client = AsyncMongoClient(MONGODB_URI, timeoutMS=MONGODB_TIMEOUT_MS, tz_aware=True)
    owned = False
    try:
        db = client[name]
        assert not await db.list_collection_names()
        owned = True
        config = replace(settings(), token_secret="preview-only-secret-" + uuid4().hex)
        await worker.create_indexes(worker.worker_collections(db, config))
        rows = [{"pid": i, "name": f"عطر آزمایشی شماره {i} | Original Source Perfume {i}", "label": f"TEST {i}",
                 "vol_idx": i, "variations": {"a": {"in_stock": True}}} for i in range(1, 31)]
        await db.products_api.insert_many(rows)
        await db.fragrantica_products.insert_many([{
            "pid": str(i), "name": f"Example Perfume {i}", "brand": "SORRAD Preview", "year": 2020,
            "genderVotes": {"votes": {"unisex": 10}}, "seasonVotes": {"winter": 10, "autumn": 8},
            "olfactory_preferences": {"temperature": "warm", "sweetness": "high"},
            "mainAccords": [{"name": "woody", "strength": 98.25, "color": "#774414"}],
            "notesTop": [{"name": "Rose", "noteId": "105"}],
            "descriptiveTags": [{"id": "luxurious", "weight": 3}, {"id": "bold", "weight": 2}],
            "longevity": {"votes": {"longLasting": 10}}, "sillage": {"votes": {"strong": 10}},
        } for i in range(1, 31)])
        fixtures = {}
        for scenario in ("success", "uncertain", "lost_response", "unavailable", "expiry_expired", "expiry_waiting", "expiry_live", "expiry_review",
                         "historical_10", "historical_6", "frozen_10"):
            # Exercise exact-case HMAC/Hash lookup and both URL-safe symbols.
            for _ in range(1000):
                fixture = order(first_name="  مشتری  ", last_name=" آزمایشی ", phone="09120000000", id="OR-TEST-" + scenario)
                token = worker.token_for_order(fixture["_id"], config.token_secret)
                if scenario != "success" or ("-" in token and "_" in token
                        and any("a" <= char <= "z" for char in token)
                        and any("A" <= char <= "Z" for char in token)):
                    break
            else:
                raise RuntimeError("Could not prepare a mixed-case URL-safe preview fixture.")
            await db.preprocess_orders.insert_one(fixture)
            token = (await worker.ensure_selection(db[worker.SELECTIONS], fixture["_id"], config)).rsplit("/", 1)[1]
            await db[worker.NOTIFICATIONS].insert_one({
                "order_id": fixture["_id"], "status": "prepared" if scenario == "expiry_waiting" else "accepted",
                "accepted_at": None if scenario == "expiry_waiting" else datetime.now(timezone.utc)
                    - timedelta(minutes=31 if scenario in {"expiry_expired", "expiry_review"} else 0, seconds=1),
            })
            if scenario == "frozen_10":
                await db[worker.SELECTIONS].update_one({"order_id": fixture["_id"]}, {"$set": {"required_count": 10}})
            if scenario.startswith("historical_"):
                count = int(scenario.rsplit("_", 1)[1])
                written = datetime.now(timezone.utc) - timedelta(milliseconds=100)
                intent_id = uuid4().hex
                names = [row["name"] for row in rows[:count]]
                await db[worker.SELECTIONS].update_one({"order_id": fixture["_id"]}, {
                    "$unset": {"required_count": ""}, "$set": {
                        "status": "submitted", "submission_id": intent_id,
                        "selected_pids": [str(i) for i in range(1, count + 1)], "selected_names": names,
                        "submitting_at": written - timedelta(milliseconds=100), "submitted_at": written,
                        "expires_at": written + timedelta(minutes=30),
                    },
                })
                await db.preprocess_orders.update_one({"_id": fixture["_id"]}, {"$set": {
                    "state": "not_seen", "tester_gender": "تستر انتخابی", "recommended_products": names,
                    "tester_selection_submission_id": intent_id, "tester_selection_written_at": written,
                }})
            if scenario == "expiry_review":
                intent_id = uuid4().hex
                names = [row["name"] for row in rows[:TESTER_SELECTION_COUNT]]
                await db[worker.SELECTIONS].update_one({"order_id": fixture["_id"]}, {"$set": {
                    "status": "review_required", "review_reason": "unverified_order_write_time",
                    "submission_id": intent_id, "selected_pids": [str(i) for i in range(1, TESTER_SELECTION_COUNT + 1)], "selected_names": names,
                }})
                await db.preprocess_orders.update_one({"_id": fixture["_id"]}, {"$set": {
                    "recommended_products": names, "tester_selection_submission_id": intent_id,
                }})
            fixtures[scenario] = {"path": "/" + token, "order_id": fixture["id"], "phone": fixture["phone"]}
        if getattr(app.state, "include_flow_v2", False):
            await import_bank(db, read_bank())
            await seed_pack_stock(db)
            await db.products_api.insert_one({
                "pid": ALIAS_PID, "name": "Canonical Alias Fixture", "vol_idx": 31,
                "variations": {"a": {"in_stock": True}},
            })
            await db.fragrantica_products.insert_one({
                "pid": ALIAS_PID, "genderVotes": {"votes": {"unisex": 10}},
                "mainAccords": [{"name": "ozonic", "strength": 80}],
            })
            for scenario in ("flow_v2_mobile", "flow_v2_desktop", "flow_v2_expired"):
                fixture = order(id="OR-TEST-" + scenario)
                if scenario == "flow_v2_desktop":
                    fixture["product_id"] = [30]
                await db.preprocess_orders.insert_one(fixture)
                with patch.object(selection_config, "TESTER_SELECTION_FLOW_VERSION", 2), patch.object(
                    selection_config, "TESTER_SELECTION_COUNT", 6,
                ):
                    link = await worker.ensure_selection(db[worker.SELECTIONS], fixture["_id"], config)
                await db[worker.NOTIFICATIONS].insert_one({
                    "order_id": fixture["_id"], "status": "accepted",
                    "accepted_at": datetime.now(timezone.utc) - timedelta(minutes=31 if scenario.endswith("expired") else 0),
                })
                fixtures[scenario] = {"path": "/" + link.rsplit("/", 1)[1], "order_id": fixture["id"]}
        app.state.db, app.state.catalog, app.state.selection_settings = db, CatalogCache(db), config
        app.state.pack_catalog = PackCatalog(db)
        output = Path("test-artifacts/selection-preview.json")
        output.parent.mkdir(exist_ok=True)
        output.write_text(json.dumps({"database": name, "fixtures": fixtures}), encoding="utf-8")
        yield
    finally:
        if owned:
            assert name.startswith("tester_selection_preview_") and name != MONGODB_DB_NAME
            await client.drop_database(name)
        await client.close()


async def set_preview_window(scenario, remaining_seconds):
    """Browser-test helper; can only touch a named synthetic, owned preview order."""
    metadata = json.loads(Path("test-artifacts/selection-preview.json").read_text(encoding="utf-8"))
    name = metadata["database"]
    assert name.startswith("tester_selection_preview_") and name != MONGODB_DB_NAME
    assert len(name.removeprefix("tester_selection_preview_")) == 32
    assert scenario in {"expiry_live", "expiry_expired", "expiry_waiting"}
    assert -60 <= remaining_seconds <= 1800
    client = AsyncMongoClient(MONGODB_URI, timeoutMS=MONGODB_TIMEOUT_MS, tz_aware=True)
    try:
        db = client[name]
        order_id = metadata["fixtures"][scenario]["order_id"]
        assert order_id == "OR-TEST-" + scenario
        fixture = await db.preprocess_orders.find_one({"id": order_id})
        assert fixture is not None
        now = (await db.command("hello"))["localTime"]
        result = await db[worker.NOTIFICATIONS].update_one({"order_id": fixture["_id"]}, {"$set": {
            "status": "accepted", "accepted_at": now - timedelta(minutes=30) + timedelta(seconds=remaining_seconds),
        }})
        assert result.matched_count == 1
    finally:
        await client.close()


async def set_preview_pack_stock(in_stock, *, only_alias_pack=False):
    metadata = json.loads(Path("test-artifacts/selection-preview.json").read_text(encoding="utf-8"))
    name = metadata["database"]
    assert name.startswith("tester_selection_preview_") and name != MONGODB_DB_NAME
    assert len(name.removeprefix("tester_selection_preview_")) == 32
    assert "flow_v2_mobile" in metadata["fixtures"] and type(in_stock) is bool
    products = {"name": {"$regex": r"^Pack perfume [0-9]+$"}}
    if only_alias_pack:
        assert in_stock
        # W08 is the only pack containing its alias slot. Stock exactly three
        # of its core slots so it also is the only complete three-slot pack.
        pack = next(pack for pack in load_packs()["packs"] if pack["pack_id"] == "W08")
        alias = next(slot for slot in pack["slots"] if slot["canonical_pid"] == ALIAS_PID)
        other_core = [slot["pid"] for slot in pack["slots"] if slot["band"] == "core" and slot != alias]
        products["pid"] = {"$in": [alias["pid"], *other_core[:2]]}
    client = AsyncMongoClient(MONGODB_URI, timeoutMS=MONGODB_TIMEOUT_MS)
    try:
        result = await client[name].products_api.update_many(
            products,
            {"$set": {"variations.a.in_stock": in_stock}},
        )
        assert result.matched_count > 0
    finally:
        await client.close()


app = FastAPI(lifespan=lifespan)
app.add_middleware(SelectionSecurity, requests_per_minute=300)
app.include_router(catalog_router)
app.include_router(selection_router)
app.include_router(pack_preview_router)
app.add_api_route("/", frontend, include_in_schema=False)
app.add_api_route("/health", health, include_in_schema=False)
app.add_api_route("/catalog-v2", catalog_preview, include_in_schema=False)
app.mount("/frontend", StaticFiles(directory=FRONTEND), name="frontend")
app.add_api_route("/{token:selection_token}", selection_frontend, include_in_schema=False)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Disposable tester-selection preview; no SMS is sent.")
    parser.add_argument("--port", type=int, default=8789)
    parser.add_argument("--flow-v2", action="store_true", help="Seed the bank, packs and Flow v2 browser fixtures.")
    args = parser.parse_args()
    app.state.include_flow_v2 = args.flow_v2
    uvicorn.run(app, host="127.0.0.1", port=args.port)
