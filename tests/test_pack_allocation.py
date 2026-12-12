import unittest
from collections import Counter
from random import Random

from app.services.matcher.pack_allocation import AllocationUnavailable, allocate_pack, allocate_ranked
from app.services.matcher.pack_matching import load_packs


def ranked_fixture(rows, original="M01", fallback=False):
    packs = [{"pack_id": pid, "gender": "men" if pid.startswith("M") else "women", "slots": [
        {"pid": pid, "canonical_pid": pid, "band": "core", "slot_id": pid + "-core"}]} for pid, _, _ in rows]
    return packs, {"pack_id": original, "perfume_scores": {}, "fallback": fallback, "ranking": [
        {"pack_id": pid, "score": score, "longevity_tiebreak": longevity} for pid, score, longevity in rows]}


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
        packs, match = ranked_fixture([("M01", 1, 0), ("W01", .75, 0), ("M02", .5, 0)])
        pack_id, score, slots = allocate_ranked(match, packs, 1, {"W01", "M02"}, {"men"})
        self.assertEqual((pack_id, score, slots[0]["pid"]), ("M02", .5, "M02"))
        with self.assertRaises(AllocationUnavailable):
            allocate_ranked(match, packs, 1, {"W01"}, {"men"})
        self.assertEqual(allocate_ranked(match, packs, 1, {"M01", "M02"}, {"men"})[0], "M01")

    def test_equivalent_pack_fallback_randomizes_when_scores_and_longevity_are_within_tolerance(self):
        packs, match = ranked_fixture([
            ("M01", .92, .8), ("M02", .8, .63), ("M04", .8, .1),
            ("M03", .8 - 4e-10, .63 - 5e-10), ("M05", .6, .99),
        ])
        available = {"M02", "M03", "M04", "M05"}
        winners = {allocate_ranked(match, packs, 1, available, {"men"}, rng=Random(seed))[0] for seed in range(20)}
        self.assertEqual(winners, {"M02", "M03"})
        self.assertEqual(allocate_ranked(match, packs, 1, available, {"men"}, rng=Random(42)),
                         allocate_ranked(match, packs, 1, available, {"men"}, rng=Random(42)))

    def test_fallback_preserves_score_priority_then_longevity_priority_and_tries_original_first(self):
        packs, match = ranked_fixture([
            ("M02", .9, .8), ("M01", .9, .8), ("M04", .8, .6), ("M03", .8, .1), ("M05", .7, .99),
        ])
        self.assertEqual(allocate_ranked(match, packs, 1, {"M02", "M01"}, {"men"}, rng=Random(4))[0], "M01")
        for seed in range(20):
            self.assertEqual(allocate_ranked(match, packs, 1, {"M02", "M04", "M03", "M05"},
                                             {"men"}, rng=Random(seed))[0], "M02")
            self.assertEqual(allocate_ranked(match, packs, 1, {"M04", "M03", "M05"},
                                             {"men"}, rng=Random(seed))[0], "M04")

    def test_tolerance_is_anchored_to_the_top_of_each_group_even_after_original_fails(self):
        packs, match = ranked_fixture([("M01", .9, 0), ("M02", .9 - 6e-10, 0), ("M03", .9 - 12e-10, 0)])
        winners = {allocate_ranked(match, packs, 1, {"M02", "M03"}, {"men"}, rng=Random(seed))[0] for seed in range(20)}
        self.assertEqual(winners, {"M02"})

    def test_fallback_without_informative_signals_randomizes_all_remaining_eligible_packs(self):
        packs, match = ranked_fixture([
            ("M01", None, 0), ("M02", None, .8), ("M03", None, .4), ("M04", None, 0), ("W01", None, 0),
        ], fallback=True)
        available = {"M02", "M03", "M04", "W01"}
        winners = {allocate_ranked(match, packs, 1, available, {"men"}, rng=Random(seed))[0] for seed in range(40)}
        self.assertEqual(winners, {"M02", "M03", "M04"})
        self.assertEqual(allocate_ranked(match, packs, 1, {*available, "M01"}, {"men"}, rng=Random(4))[0], "M01")
