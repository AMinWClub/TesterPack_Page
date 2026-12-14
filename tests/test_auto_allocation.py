"""Automatic allocation policy tests using the bundled, checksum-verified matrix."""
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app.services import auto_preferences as pref, auto_tester as auto, default_packs as defaults

SEED = Path(__file__).resolve().parents[1] / "data/default_packs/v1.json"
CAT = auto.load_catalog()


def purchase(number, *pids, **fields):
    return {"id": f"OR{number}", "date_paid": "2018-01-02T03:04:05Z",
            "product_id": list(pids), "product_name": [f"عطر {p}" for p in pids], **fields}


class PreferenceTests(unittest.TestCase):
    def events(self, *orders):
        return pref.favorites(auto.HistoryMap(CAT, []), orders[0], orders[1:], Counter())

    def test_share_threshold_and_independent_orders(self):
        for events, expected in [("AA", "A"), ("AAAAB", "A"), ("AABC", "A"), ("AABCD", ""),
                                 ("AABB", "AB"), ("ABC", "")]:
            n, refs = self.events(*(purchase(i, p) for i, p in enumerate(events)))
            self.assertEqual(n, len(events))
            self.assertEqual([x["pid"] for x in refs], list(expected))
            for ref in refs:
                self.assertEqual(ref["purchase_count"], events.count(ref["pid"]))
                self.assertEqual(ref["purchase_share"], ref["purchase_count"]/n)

    def test_current_order_units_names_aliases_and_outside_matrix(self):
        n, refs = self.events(
            purchase(1, 7292, "6086", "6086", "old", product_quantity=[5, 2, 1, 1],
                     product_name=["عطر الف", "عطر الف", "عطر الف", "عطر يك|A"]),
            purchase(2, "7292", "new", id="IP42", product_name=["عطر ب", "عطر یک | A"],
                     date_paid=datetime(2017, 1, 1, tzinfo=timezone.utc)))
        self.assertEqual(n, 4)
        self.assertEqual([(r["pid"], r["purchase_count"], r["purchase_share"]) for r in refs],
                         [("6086", 2, .5), ("new", 2, .5)])

    def test_research_filters_and_separate_exclusions(self):
        current = purchase(1, "6086", "bad", "non", "candle", "pack", "kit", "zero", None,
                           product_name=["عطر الف", None, "هدیه", "شمع معطر", "پک تستر عطر",
                                         "بسته‌تستر عطر", "عطر صفر", "عطر"],
                           product_quantity=[2, 1, 1, 1, 1, 1, 0, 3])
        rows = [purchase(2, 7292, state="shipping-CaNcElLeD-now"), purchase(3, 7292, status="unpaid"),
                purchase(4, 7292, date_paid=None), purchase(5, 7292, date_paid="invalid"),
                purchase(6, 7292, id="ZZ1"), purchase(7, 7292, date_paid=False),
                purchase(8, 7292, product_name=[]), purchase(9, 7292), purchase(9, 7292),
                purchase(10, "5829", date_paid="", recommended_products=["تستر قدیمی"])]
        self.assertEqual(self.events(current, *rows), (1, []))
        mapping = auto.HistoryMap(CAT, [{"pid": "7608", "name": "تستر قدیمی"}])
        self.assertTrue({"6086", "5829", "7608"} <= auto.exclusions(mapping, current, rows))

    def test_single_nearest_across_genders_and_out_of_stock_reference(self):
        reference = "6086"
        stock = set(CAT.pids) - {reference, "7608"}
        for gender, target in auto.TARGETS.items():
            chosen, audit = pref.nearest(CAT, stock, gender, [{"pid": reference}])
            self.assertEqual(len(set(chosen)), 10)
            for sex, count in target.items():
                distances = sorted(CAT.distance(reference, p) for p in stock if CAT.gender[p] == sex)
                self.assertEqual(sorted(CAT.distance(reference, p) for p in chosen if CAT.gender[p] == sex),
                                 distances[:count])
            self.assertEqual(len(audit["reference_assignments"]), 10)

    def test_two_references_optimal_disjoint_assignment(self):
        refs = ["6086", "5829"]
        pool = [p for g, n in auto.TARGETS["mix"].items()
                for p in [x for x in CAT.pids if CAT.gender[x] == g and x not in refs][:n+1]]
        chosen, audit = pref.nearest(CAT, pool, "mix", [{"pid": p} for p in refs])
        assignments = audit["reference_assignments"]
        self.assertEqual(len(set(chosen)), 10)
        self.assertEqual(Counter(CAT.gender[p] for p in chosen), {"men": 4, "women": 6})
        self.assertEqual(Counter(x["reference_pid"] for x in assignments), dict.fromkeys(refs, 5))
        optimum = min(sum(CAT.distance(refs[int(p not in first)], p) for p in group)
                      for group in combinations(pool, 10) if sum(CAT.gender[p] == "men" for p in group) == 4
                      for first in combinations(group, 5))
        self.assertAlmostEqual(sum(x["distance"] for x in assignments), optimum)


class DefaultPackV2Tests(unittest.TestCase):
    def setUp(self):
        self.doc = defaults.read_seed(SEED.with_name("v2.json"))

    def test_exact_conversion_only_olfactory_seed(self):
        self.assertEqual(self.doc["version"], 2)
        self.assertEqual(self.doc["effective_from"], datetime(2026, 12, 15, tzinfo=timezone.utc))
        expected = [
            ("M1", "men", "5811 7725 6843 7647 7575 7598 6389 7079 7693 5315"),
            ("W1", "women", "5804 6409 5817 5993 7248 5338 5257 4380 7494 7509"),
            ("X1", "mix", "5901 6389 7079 5315 5247 6409 6085 7259 5257 5252"),
        ]
        self.assertEqual(len(self.doc["packs"]), len(expected))
        for pack, (key, gender, sequence) in zip(self.doc["packs"], expected):
            with self.subTest(pack=key):
                pids = sequence.split()
                self.assertEqual(pack, {"pack_id": key, "gender": gender, "strategy": "olfactory",
                                        "items": [{"pid": p} for p in pids]})
                self.assertEqual([CAT.canonical(p) for p in pids], pids)
                self.assertEqual(len(set(pids)), 10)
                self.assertEqual(Counter(CAT.gender[p] for p in pids), Counter(auto.TARGETS[gender]))
                for p in pids:
                    self.assertIn(auto.CONVERSION, CAT.commercial.get(p, {}), p)

    def test_invalid_olfactory_items(self):
        for change in ({"role": "conversion"}, {"pid": 5811}, {"pid": "7725"},
                       {"pid": "5804"}, {"pid": "99999999"}):
            with self.subTest(change=change):
                invalid = deepcopy(self.doc)
                invalid["packs"][0]["items"][0].update(change)
                with self.assertRaises(auto.AutoSelectionError):
                    defaults.validate(invalid, CAT)

    def test_each_removed_item_uses_nearest_eligible_same_gender_replacement(self):
        for pack in self.doc["packs"]:
            pids = [item["pid"] for item in pack["items"]]
            for i, original in enumerate(pids):
                with self.subTest(pack=pack["pack_id"], pid=original):
                    chosen, audit = defaults.allocate(self.doc, CAT, CAT.pids, pack["gender"],
                                                      {original: "previous_purchase"}, "order")
                    candidates = [p for p in CAT.pids if p not in pids and CAT.gender[p] == CAT.gender[original]]
                    nearest = min(candidates, key=lambda p: (CAT.distance(original, p), -CAT.score(p), p))
                    self.assertEqual(chosen, pids[:i] + [nearest] + pids[i+1:])
                    self.assertEqual(audit["replacements"], [{
                        "original_pid": original, "replacement_pid": nearest,
                        "reason": "previous_purchase", "method": "olfactory",
                    }])


class DefaultPackTests(unittest.TestCase):
    def setUp(self):
        self.doc = defaults.read_seed(SEED)
        self.male = self.doc["packs"][0]
        self.pids = [x["pid"] for x in self.male["items"]]

    def test_seed_source_ranks_and_all_quotas(self):
        self.assertEqual([p["pack_id"] for p in self.doc["packs"]], ["M1", "W1", "X1"])
        for pack in self.doc["packs"]:
            chosen, metrics = defaults.allocate(self.doc, CAT, CAT.pids, pack["gender"], {}, "order")
            self.assertFalse(metrics["replacements"])
            self.assertEqual([i["role"] for i in pack["items"]], ["conversion"]*10)
            for g, quota in auto.TARGETS[pack["gender"]].items():
                ranks = [CAT.commercial[p]["conversion"]["rank"] for p in chosen if CAT.gender[p] == g]
                self.assertEqual(ranks, list(range(1, quota+1)))

    def test_invalid_snapshots(self):
        for change in (lambda d: d["packs"].pop(), lambda d: d["packs"][0]["items"].pop(),
                       lambda d: d.update(version=True), lambda d: d["packs"][1].update(pack_id="M1"),
                       lambda d: d["packs"][0]["items"][0].update(pid="6072"),
                       lambda d: d["packs"][0]["items"][0].update(role="unknown"),
                       lambda d: d["packs"][0]["items"][0].update(pid="7263"),
                       lambda d: d["packs"][0].update(strategy="unknown")):
            doc = deepcopy(self.doc)
            change(doc)
            with self.assertRaises(auto.AutoSelectionError):
                defaults.validate(doc, CAT)

    def test_source_ranking_collapses_workbook_aliases(self):
        self.assertEqual(CAT.canonical("4189"), "6204")
        self.assertEqual(CAT.commercial["6204"]["conversion"]["source_rank"], 14)
        self.assertIn("6204", auto.exclusions(auto.HistoryMap(CAT, []), {"product_id": [4189]}, []))
        self.male["items"][0]["pid"] = "6204"
        self.male["items"][1]["pid"] = "4189"
        with self.assertRaises(auto.AutoSelectionError):
            defaults.validate(self.doc, CAT)

    def test_multiple_packs_best_fit_and_seeded_ties(self):
        self.doc["version"] = 2
        second = deepcopy(self.male)
        second["pack_id"] = "M2"
        second["items"][0]["pid"] = "7727"
        self.doc["packs"].append(second)
        defaults.validate(self.doc, CAT)
        def select(seed, excluded):
            return defaults.allocate(self.doc, CAT, CAT.pids, "men", excluded, seed)[1]["pack_id"]
        self.assertEqual(select(1, {"5562": "previous_purchase"}), "M2")
        self.assertEqual({select(i, {}) for i in range(20)}, {"M1", "M2"})
        self.assertEqual(select(12, {}), select(12, {}))

    def test_preserve_reserve_then_repair_mixed_gender(self):
        excluded = {"5562": "previous_purchase", "6072": "previous_tester"}
        chosen, info = defaults.allocate(self.doc, CAT, CAT.pids, "mix", excluded, 1)
        self.assertEqual(chosen, ["7712", "7263", "7745", "5811", "5840", "6944", "5247",
                                  "5261", "5804", "5392"])
        self.assertEqual([c["reason"] for c in info["replacements"]], list(excluded.values()))
        self.assertEqual([c["method"] for c in info["replacements"]], ["conversion"]*2)

    def test_repeat_and_matrix_replacements_and_shortage(self):
        remaining = self.pids[1:]
        extras = [p for p in CAT.pids if p not in self.pids and CAT.gender[p] == "men"]
        pool = [p for p in extras if "conversion" not in CAT.commercial.get(p, {})]
        def repair(candidates, method, expected):
            chosen, info = defaults.allocate(self.doc, CAT, remaining+candidates, "men", {}, "x")
            self.assertEqual(chosen, [expected]+remaining)
            self.assertEqual(info["replacements"][0]["method"], method)
        first = min((CAT.commercial[p]["repeat"]["rank"], p)
                    for p in pool if "repeat" in CAT.commercial.get(p, {}))[1]
        repair(pool, "repeat", first)
        self.male["items"][0]["role"] = "repeat"
        repair(extras, "repeat", "7727")
        repair(["7585"], "conversion", "7585")
        plain = [p for p in pool if p not in CAT.commercial]
        repair(plain, "olfactory", min(plain, key=lambda p: CAT.distance(self.pids[0], p)))
        self.male["strategy"] = "olfactory"
        for item in self.male["items"]:
            del item["role"]
        self.doc["version"] = 2
        defaults.validate(self.doc, CAT)
        repair(extras, "olfactory", min(extras, key=lambda p: CAT.distance(self.pids[0], p)))
        with self.assertRaisesRegex(auto.AutoSelectionError, "insufficient_stock"):
            defaults.allocate(self.doc, CAT, remaining, "men", {}, "x")


class RouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.service = auto.AutoRelease(SimpleNamespace(database={}))
        self.service.default_snapshot = defaults.read_seed(SEED)
        self.current = {"_id": "test-order", "tester_gender": "mix"}
        self.stock = {p: [(p, "name-"+p)] for p in CAT.pids if p != "6086"}

    async def propose(self, *pids):
        refs = [{"pid": p, "purchase_count": 2, "purchase_share": 1/len(pids)} for p in pids]
        return await self.service.propose(self.current, CAT, self.stock, "mix", {}, 2*len(pids), refs)

    async def test_unavailable_reference_and_valid_frozen_audits(self):
        single = await self.propose("6086", "outside")
        self.assertEqual(single["strategy"], "preference")
        self.assertEqual(single["unavailable_reference_pids"], ["outside"])
        self.assertEqual({x["reference_pid"] for x in single["reference_assignments"]}, {"6086"})
        default = await self.propose("outside")
        self.assertEqual((default["segment"], default["strategy"]), ("preference", "default_pack"))
        self.assertEqual(default["fallback_reasons"], ["reference_outside_matrix"])
        for audit in [single, default]:
            self.assertNotIn("conversion_quota", audit)
            self.assertEqual(auto.frozen_names(CAT, self.stock, "mix", "mix", audit), audit["selected_names"])
            with self.assertRaises(auto.AutoSelectionError):
                auto.frozen_names(CAT, self.stock, "mix", "mix", dict(audit, strategy="hybrid_fallback"))
            with self.assertRaises(auto.AutoSelectionError):
                auto.frozen_names(CAT, self.stock, "mix", "mix", dict(audit, strategy="unknown"))

    async def test_chronological_fallbacks_cache_and_privacy(self):
        self.service.default_snapshot = None
        with patch.object(defaults, "effective", new=AsyncMock(side_effect=RuntimeError("secret"))) as read, \
                self.assertLogs(auto.logger, "INFO") as logs:
            audit = await self.propose("outside")
            other = await self.propose()
        self.assertEqual(audit["fallback_reasons"], ["reference_outside_matrix", "default_pack_read_failed"])
        self.assertEqual(audit["strategy"], "hybrid_fallback")
        self.assertEqual(other["segment"], "general")
        self.assertIn("hybrid_score", audit)
        self.assertNotIn("secret", "".join(logs.output))
        self.assertTrue(all("order_id=test-order" in x for x in logs.output))
        read.assert_awaited_once()

    async def test_preference_and_repair_exceptions_do_not_block_hybrid(self):
        with patch.object(pref, "nearest", side_effect=ValueError("private")), \
                patch.object(defaults, "allocate", side_effect=ValueError("private")):
            audit = await self.propose("6086")
        self.assertEqual(audit["fallback_reasons"], ["preference_failed", "default_pack_failed"])
        self.assertEqual(audit["strategy"], "hybrid_fallback")
        self.assertNotIn("6086", audit["canonical_pids"])

    async def test_insufficient_preference_and_default_and_hybrid_release(self):
        source = self.current
        self.stock = {}
        self.service.orders.update_one = AsyncMock(return_value=SimpleNamespace(modified_count=1))
        async def route(*args, **kwargs):
            return await self.propose("6086")
        self.service._allocate_and_release = route
        with self.assertLogs(auto.logger, "INFO") as logs:
            await self.service.release({"_id": source["_id"], "state": "pending"}, collation="simple")
        write = self.service.orders.update_one.call_args.args[1]
        self.assertEqual(write["$set"], {"state": "not_seen"})
        output = " ".join(logs.output)
        for event in ("preference_insufficient_stock", "default_pack_insufficient_stock",
                      "insufficient_gender_stock", "released_without_auto_selection", "failure_audit_unavailable"):
            self.assertIn(event, output)
