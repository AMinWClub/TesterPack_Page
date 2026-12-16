"""Regression tests for lifetime exclusions and customer/matcher enforcement."""
import unittest
from unittest.mock import patch

from pymongo.errors import AutoReconnect

from app.services.matcher import selection_history as history
from tests import test_selections as fixtures
from tests.test_tester_sms_worker import FakeDatabase


class SelectionHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_history_names_aliases_current_and_other_customers(self):
        current = fixtures.order(product_id=[1], product_name=["عطر الف"], recommended_products=["current ignored"])
        rows = [current,
                fixtures.order(phone="+989123456789", state="done", product_id=[2],
                               recommended_products=[" عطر يك | X ", None, 123, "unmapped"]),
                fixtures.order(phone="۰۹۱۲۳۴۵۶۷۸۹", state="not_seen", product_id=[3], date_paid=None),
                fixtures.order(phone="00989123456789", state="done", product_id=[18]),
                fixtures.order(phone="٩١٢٣٤٥٦٧٨٩", state="done", product_id=[19]),
                fixtures.order(state="shipping-CaNcElLeD-now", product_id=[9], recommended_products=["cancelled"]),
                fixtures.order(phone="09111111111", state="done", product_id=[10])]
        db = FakeDatabase(rows)
        db["products_api"].documents.extend([
            {"pid": 11, "name": "عطر الف"},
            {"pid": 12, "name": "عطر یک|X"},
            {"pid": 13, "name": "current ignored"},
            {"pid": 14, "name": "cancelled"},
        ])
        db["products"].documents.append({"pid": 15, "name": "عطر یک | X"})
        packs = [{"slots": [{"pid": "16", "canonical_pid": "15"}]}]
        with patch.object(history, "known_aliases", return_value={"17": "16"}):
            blocked = await history.excluded_pids(db, db["preprocess_orders"], current, packs=packs)
        self.assertEqual(blocked, {"1", "2", "3", "11", "12", "15", "16", "17", "18", "19"})
        self.assertEqual(db.writes, 0)

    async def test_history_query_failure_is_not_an_empty_history(self):
        current = fixtures.order()
        db = FakeDatabase([current])
        with patch.object(db["preprocess_orders"], "find", side_effect=AutoReconnect("private")):
            with self.assertRaises(AutoReconnect):
                await history.excluded_pids(db, db["preprocess_orders"], current, packs=[])

    def test_exact_name_mapping_does_not_match_substrings(self):
        pids, unresolved = history.expand_identities(set(), {"عطر الف"}, [
            {"pid": "1", "name": "عطر الف"},
            {"pid": "2", "name": "عطر الف اینتنس"},
        ], [], {})
        self.assertEqual((pids, unresolved), ({"1"}, 0))


class LegacySelectionHistoryTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.SelectionTests.asyncSetUp
    call = fixtures.SelectionTests.call
    stored_order = fixtures.SelectionTests.stored_order
    selection = fixtures.SelectionTests.selection

    async def test_catalog_hides_history_but_submit_accepts_customer_choice(self):
        self.db["preprocess_orders"].documents.append(fixtures.order(
            state="not_seen", product_id=[1], recommended_products=[self.rows[1]["name"]]))
        self.db["products_api"].documents.extend(self.rows)
        status, body, _ = await self.call()
        self.assertEqual(status, 200)
        self.assertEqual(body["selection"]["purchased_excluded_pids"], ["1", "2"])
        self.assertEqual(body["selection"]["mandatory_excluded_pids"], [])
        status, body, _ = await self.call("submit", pids=self.pids)
        self.assertEqual(status, 200, body)
        self.assertEqual(self.selection["status"], "submitted")
        self.assertEqual(self.selection["selected_pids"], self.pids)

    async def test_history_failure_does_not_block_context_or_submit(self):
        with patch.object(self.db["preprocess_orders"], "find", side_effect=AutoReconnect("private")):
            status, body, _ = await self.call()
            self.assertEqual(status, 200)
            self.assertEqual(body["selection"]["purchased_excluded_pids"], [])
        self.assertEqual(self.selection["history_excluded_pids"], [])
        # Recovery must not suddenly tighten the already relaxed link.
        self.db["preprocess_orders"].documents.append(fixtures.order(state="not_seen", product_id=[1]))
        self.assertEqual((await self.call("submit", pids=self.pids))[0], 200)

    async def test_history_failure_keeps_current_purchase_exclusion(self):
        self.stored_order["product_id"] = [1]
        with patch.object(self.db["preprocess_orders"], "find", side_effect=AutoReconnect("private")):
            status, body, _ = await self.call()
            self.assertEqual(status, 200)
            self.assertEqual(body["selection"]["purchased_excluded_pids"], ["1"])
        status, body, _ = await self.call("submit", pids=self.pids)
        self.assertEqual((status, body["detail"]["code"]), (422, "purchased_product"))
