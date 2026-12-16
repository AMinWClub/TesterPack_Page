"""Regression: history is an allocation filter, never a pack ranking input."""
import unittest
from unittest.mock import AsyncMock, patch

from app.services.matcher import pack_allocation, selection_allocation


def slot(pid, band, canonical=None):
    return {"pid": pid, "canonical_pid": canonical or pid, "slot_id": f"s:{pid}", "band": band}


class MatchedPackCompletionTests(unittest.IsolatedAsyncioTestCase):
    async def test_shortfall_keeps_valid_matched_choices_and_uses_conversion_rank(self):
        pack = {"pack_id": "M01", "gender": "men", "slots": [
            slot("a", "core"), slot("b", "core"), slot("c", "near"),
            slot("d", "medium"), slot("e", "far")]}
        other = {"pack_id": "M02", "gender": "men", "slots": [slot("x", "core"), slot("y", "near")]}
        metadata = {"aliases": {"x_alias": "x"}, "gender": {p: "men" for p in ("a", "b", "c", "d", "e", "x", "y", "z")},
                    "commercial": {"x": {"conversion": {"rank": 1}}, "y": {"conversion": {"rank": 2}},
                                   "z": {"conversion": {"rank": 3}}}}
        rows = [{"pid": p, "name": p} for p in ("a", "b", "c", "d", "e", "x", "x_alias", "y", "z")]
        with patch.object(selection_allocation, "commercial_metadata", return_value=metadata):
            result = await selection_allocation.allocate_matched(None, AsyncMock(return_value=rows),
                pack, [pack, other], ["men"], 5, {}, rows, {"b", "e"})
        self.assertEqual({s["pid"] for s in result}, {"a", "c", "d", "x", "y"})
        self.assertEqual({s["pid"] for s in result if s.get("source") == "conversion"}, {"x", "y"})
        self.assertEqual(len({s["canonical_pid"] for s in result}), 5)

    async def test_missing_commercial_metadata_still_fills_from_allowed_stock(self):
        pack = {"pack_id": "M01", "gender": "men", "slots": [slot("a", "core")]}
        other = {"pack_id": "M02", "gender": "men", "slots": [slot("b", "near")]}
        rows = [{"pid": p, "name": p} for p in ("a", "b")]
        with patch.object(selection_allocation, "commercial_metadata", return_value={}):
            result = await selection_allocation.allocate_matched(None, AsyncMock(return_value=rows),
                pack, [pack, other], ["men"], 2, {}, rows, set())
        self.assertEqual({s["pid"] for s in result}, {"a", "b"})
        self.assertEqual(result[-1]["source"], "catalog")

    def test_partial_is_opt_in_for_other_allocator_callers(self):
        pack = {"pack_id": "M01", "gender": "men", "slots": [slot("a", "core")]}
        with self.assertRaises(pack_allocation.AllocationUnavailable):
            pack_allocation.allocate_pack(pack, 2, {}, {"a"})
        self.assertEqual(len(pack_allocation.allocate_pack(pack, 2, {}, {"a"}, allow_partial=True)), 1)
