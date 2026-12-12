import unittest
from collections import Counter
from random import Random

from app.services.matcher.pack_allocation import AllocationUnavailable, allocate_pack, allocate_ranked
from app.services.matcher.pack_matching import load_packs


class PackAllocationTests(unittest.TestCase):
    def setUp(self):
        self.pack = load_packs()["packs"][0]
        self.slots = self.pack["slots"]
        self.available = {slot["pid"] for slot in self.slots}
        self.core = [slot["pid"] for slot in self.slots if slot["band"] == "core"]

    def test_all_ten_capacities(self):
        expected = [(1, 0, 0, 0), (2, 0, 0, 0), (2, 1, 0, 0), (2, 1, 1, 0),
                    (2, 1, 1, 1), (3, 1, 1, 1), (3, 2, 1, 1), (4, 2, 1, 1),
                    (4, 2, 2, 1), (4, 2, 2, 2)]
        for capacity, quota in enumerate(expected, 1):
            with self.subTest(capacity=capacity):
                result = allocate_pack(self.pack, capacity, {}, self.available, rng=Random(10))
                counts = Counter(slot["band"] for slot in result)
                self.assertEqual(tuple(counts[band] for band in ("core", "near", "medium", "far")), quota)
                self.assertEqual(len({s["pid"] for s in result}), capacity)
                self.assertEqual(len({s["canonical_pid"] for s in result}), capacity)

    def test_core_prioritizes_scores_and_randomizes_ties_and_other_bands(self):
        scores = dict(zip(self.core, [None, -.5, .8, .8]))
        results = [allocate_pack(self.pack, 6, scores, self.available, rng=Random(seed)) for seed in range(20)]
        self.assertEqual({row[0]["pid"] for row in results}, set(self.core[2:]))
        self.assertTrue(all(result[2]["pid"] == self.core[1] for result in results))
        for band in ("near", "medium", "far"):
            self.assertEqual(len({slot["pid"] for result in results for slot in result if slot["band"] == band}), 2)

    def test_substitutes_same_band_then_nearest_without_spending_another_quota(self):
        scores = {pid: 10 - i for i, pid in enumerate(self.core)}
        available = self.available - {self.core[0]}
        result = allocate_pack(self.pack, 5, scores, available, rng=Random(4))
        replacement = next(slot for slot in result if slot.get("replaced_pid") == self.core[0])
        self.assertEqual((replacement["band"], replacement["pid"]), ("core", self.core[2]))
        available -= {self.core[1], self.core[2]}
        result = allocate_pack(self.pack, 5, scores, available, rng=Random(4))
        self.assertEqual(Counter(slot["band"] for slot in result), {"core": 1, "near": 2, "medium": 1, "far": 1})
        self.assertEqual([slot["band"] for slot in result if slot["requested_band"] == "core"], ["core", "near"])

    def test_duplicates_and_insufficient_stock(self):
        slots = [
            {"pid": "1", "canonical_pid": "9", "band": "core", "slot_id": "c1"},
            {"pid": "2", "canonical_pid": 9, "band": "core", "slot_id": "c2"},
            {"pid": "1", "canonical_pid": "10", "band": "near", "slot_id": "n1"},
            {"pid": "3", "canonical_pid": "11", "band": "medium", "slot_id": "m1"},
        ]
        result = allocate_pack({"slots": slots}, 2, {"1": 1}, {"1", "2", "3"})
        self.assertEqual([s["pid"] for s in result], ["1", "3"])
        with self.assertRaises(AllocationUnavailable):
            allocate_pack({"slots": slots}, 3, {"1": 1}, {"1", "2", "3"})
        with self.assertRaises(AllocationUnavailable):
            allocate_pack(self.pack, 5, {}, set())
        with self.assertRaises(ValueError):
            allocate_pack(self.pack, 11, {}, self.available)

    def test_ranked_fallback_keeps_gender_and_preserves_original_match(self):
        def pack(name, gender, pid):
            return {"pack_id": name, "gender": gender, "slots": [
                {"pid": pid, "canonical_pid": pid, "band": "core", "slot_id": name + "-core"}]}

        packs = [pack("M01", "men", "1"), pack("W01", "women", "2"), pack("M02", "men", "3")]
        match = {"pack_id": "M01", "perfume_scores": {},
                 "ranking": [{"pack_id": p["pack_id"], "score": 1 - i / 4} for i, p in enumerate(packs)]}
        pack_id, score, slots = allocate_ranked(match, packs, 1, {"2", "3"}, {"men"})
        self.assertEqual((pack_id, score, slots[0]["pid"]), ("M02", .5, "3"))
        with self.assertRaises(AllocationUnavailable):
            allocate_ranked(match, packs, 1, {"2"}, {"men"})
        self.assertEqual(allocate_ranked(match, packs, 1, {"1", "3"}, {"men"})[0], "M01")
