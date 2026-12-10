import random
import unittest

from app.catalog_preview import random_questions
from app.services.questionnaire.mapping import build_profile
from app.services.matcher.pack_matching import (
    features, load_packs, match, pack_score, signal_value, prepare_signals,
    group_signals, perfume_score, PackDataError,
)


def signal(field="notes", values=(74,), mode="any_present", polarity="positive", weight=1, qid=871):
    return {"field":field, "values":list(values), "mode":mode, "polarity":polarity,
            "weight":weight, "question_id":qid}


class PackMatchingTests(unittest.TestCase):
    def setUp(self):
        self.data = load_packs()
        self.items = {}
        for p in self.data["packs"]:
            for s in p["slots"]:
                self.items[s["pid"]] = features({
                    "notesUnsorted":[{"noteId":74 if int(s["pid"]) % 2 else 139}],
                    "mainAccords":[{"name":"vanilla","strength":100 if int(s["pid"]) % 2 else 40}],
                    "descriptiveTags":[{"id":"calming","weight":2}],
                    "olfactory_preferences":{"temperature":"warm","sweetness":"high","freshness":"low"},
                    "seasonVotes":{"votes":{"day":2,"night":3}},
                    "sillage":{"votes":{"strong":2,"moderate":2}},
                    "longevity":{"votes":{"moderate":1,"eternal":1}},
                })
        self.profile = {"filters":{"allowed_pack_genders":["men"]}, "mapping_sha256":"test",
                        "positive_signals":[], "negative_signals":[]}

    def test_pack_inventory(self):
        self.assertEqual(len(self.data["packs"]),28)
        self.assertEqual(sum(len(p["slots"]) for p in self.data["packs"]),280)
        self.assertEqual(len(self.items),143)

    def test_modes(self):
        item = features({"notesUnsorted":[{"noteId":"74"}],
                         "mainAccords":[{"name":"vanilla","strength":80}],
                         "descriptiveTags":[{"id":"calming","weight":2}],
                         "olfactory_preferences":{"temperature":"warm"},
                         "seasonVotes":{"votes":{"day":2,"night":3}},
                         "sillage":{"votes":{"strong":1,"moderate":1}},
                         "longevity":{"votes":{"moderate":1,"eternal":1}}})
        self.assertEqual(signal_value(signal(), item),1)
        self.assertEqual(signal_value(signal(polarity="negative"),item),0)
        self.assertEqual(signal_value(signal("mainAccords",["vanilla","sweet"],"any_max"),item),.8)
        self.assertAlmostEqual(signal_value(signal("descriptiveTags",["calming"],"any_max"),item),2/3)
        self.assertEqual(signal_value(signal("olfactory_preferences.temperature",["cool"],"target"),item),0)
        self.assertAlmostEqual(signal_value(signal("sillage",["moderate"],"target"),item),5/6)
        self.assertEqual(signal_value(signal("sillage",["strong","enormous"],"avoid_high","negative"),item),.5)
        self.assertEqual(signal_value(signal("longevity",[],"prefer_higher"),item),.75)
        self.assertEqual(signal_value(signal("seasonVotes",["night"],"day_night_share"),item),.6)
        self.assertIsNone(signal_value(signal(),features({})))

    def test_aggregation(self):
        self.assertAlmostEqual(pack_score([.95,.9,.45,.3]),.815)
        weak=signal(weight=.35)
        strong=signal(weight=1,qid=521)
        self.profile["positive_signals"]=[weak,strong]
        active,_=prepare_signals(self.profile,list(self.items.values()))
        self.assertEqual(active,[strong])
        self.profile["negative_signals"]=[signal(polarity="negative",weight=.35,qid=881)]
        active,ignored=prepare_signals(self.profile,list(self.items.values()))
        self.assertEqual(active,[strong])
        self.assertEqual(ignored[0]["reason"],"conflict")
        self.assertEqual(perfume_score(features({}),group_signals(active)),.5)

    def test_direct_dislike_has_independent_priority(self):
        positive = [signal("mainAccords", ["woody"], "any_max", weight=.7, qid=512),
                    signal("descriptiveTags", ["bold"], "any_max", weight=.7, qid=412)]
        negative = signal(polarity="negative", qid=881)
        groups = group_signals(positive + [negative])
        disliked = features({"notesTop":[{"noteId":74}],
                             "mainAccords":[{"name":"woody","strength":100}],
                             "descriptiveTags":[{"id":"bold","weight":3}]})
        clean = features({"notesTop":[{"noteId":139}],
                          "mainAccords":[{"name":"citrus","strength":100}],
                          "descriptiveTags":[{"id":"calming","weight":3}]})
        self.assertAlmostEqual(perfume_score(disliked, groups), 1/3)
        self.assertAlmostEqual(perfume_score(clean, groups), 2/3)
        self.assertEqual(perfume_score(disliked, group_signals([negative])), 0.)
        self.assertEqual(perfume_score(clean, group_signals([negative])), 1.)
        self.assertEqual(perfume_score(features({}), groups), .5)

    def test_direct_accord_penalty_is_proportional(self):
        negative = signal("mainAccords", ["vanilla", "caramel"], "any_max",
                          polarity="negative", qid=861)
        item = features({"mainAccords":[{"name":"vanilla","strength":60},
                                        {"name":"caramel","strength":40}]})
        self.assertAlmostEqual(perfume_score(item, group_signals([negative])), .4)
        positive = signal("mainAccords", ["vanilla"], "any_max", qid=512)
        self.assertAlmostEqual(perfume_score(item, group_signals([negative, positive])), 1.4/3)

    def test_pack_ranking_respects_direct_dislike_example(self):
        data = {"pack_version":"test", "packs":[p for p in self.data["packs"] if p["pack_id"] in {"M01","M02"}]}
        # Use independent synthetic PIDs so shared real members do not affect the fixture.
        from copy import deepcopy
        data = deepcopy(data)
        items = {}
        for i, p in enumerate(data["packs"]):
            for j, slot in enumerate(p["slots"]):
                slot["pid"] = str(10000 + i*10 + j)
                items[slot["pid"]] = features({
                    "notesTop":[{"noteId":74 if i == 0 else 139}],
                    "mainAccords":[{"name":"woody" if i == 0 else "citrus","strength":100}],
                    "descriptiveTags":[{"id":"bold" if i == 0 else "calming","weight":3}],
                })
        self.profile["positive_signals"] = [signal("mainAccords", ["woody"], "any_max", weight=.7, qid=512),
                                            signal("descriptiveTags", ["bold"], "any_max", weight=.7, qid=412)]
        self.profile["negative_signals"] = [signal(polarity="negative", qid=881)]
        result = match(self.profile, data, items)
        self.assertEqual(result["pack_id"], "M02")
        self.assertAlmostEqual(result["score"], 2/3)

    def test_gender_and_fallback(self):
        result=match(self.profile,self.data,self.items,rng=random.Random(3))
        self.assertTrue(result["fallback"])
        self.assertEqual(result["tie_count"],11)
        self.assertIsNone(result["score"])
        self.profile["positive_signals"]=[signal()]
        result=match(self.profile,self.data,self.items,rng=random.Random(3))
        self.assertFalse(result["fallback"])
        self.assertEqual(result["gender"],"men")
        self.assertEqual(len(result["perfumes"]),10)
        self.assertEqual(len(result["ranking"]),11)
        self.assertEqual(result["score"],result["ranking"][0]["score"])
        self.assertTrue(all(p["score"] is not None for p in result["perfumes"]))

    def test_non_discriminative_and_missing(self):
        self.profile["positive_signals"]=[signal("descriptiveTags",["calming"],"any_max")]
        result=match(self.profile,self.data,self.items)
        self.assertTrue(result["fallback"])
        pid=next(s["pid"] for p in self.data["packs"] if p["gender"]=="men"
                 for s in p["slots"] if s["band"]=="core")
        del self.items[pid]
        with self.assertRaises(PackDataError):
            match(self.profile,self.data,self.items)

    def test_non_discriminative_stronger_does_not_suppress_informative(self):
        strong = signal("sillage", ["strong"], "target", weight=1, qid=741)
        weak = signal("sillage", ["strong", "enormous"], "avoid_high",
                      polarity="negative", weight=.7, qid=8104)
        self.profile["positive_signals"] = [strong]
        self.profile["negative_signals"] = [weak]
        # Both perfumes are equally distant from strong; only one is high.
        items = [features({"sillage":{"votes":{"moderate":1}}}),
                 features({"sillage":{"votes":{"enormous":1}}})]
        active, ignored = prepare_signals(self.profile, items)
        self.assertEqual(active, [weak])
        self.assertEqual(ignored, [{"question_id":741, "reason":"non_discriminative_or_missing"}])
        self.assertEqual(self.profile["positive_signals"], [strong])
        self.assertEqual(self.profile["negative_signals"], [weak])

    def test_reported_scores_distinguish_unknown_from_zero_and_partial(self):
        from copy import deepcopy
        data = deepcopy(self.data)
        data["packs"] = [data["packs"][0]]
        pack = data["packs"][0]
        self.profile["filters"]["allowed_pack_genders"] = [pack["gender"]]
        self.profile["positive_signals"] = [signal(), signal("mainAccords", ["woody"], "any_max", qid=512)]
        core = [s["pid"] for s in pack["slots"] if s["band"] == "core"]
        other = [s["pid"] for s in pack["slots"] if s["band"] != "core"]
        items = {
            core[0]: features({"notesTop":[{"noteId":74}], "mainAccords":[{"name":"woody","strength":100}]}),
            core[1]: features({"notesTop":[{"noteId":139}], "mainAccords":[{"name":"citrus","strength":100}]}),
            core[2]: features({"descriptiveTags":[{"id":"bold","weight":3}]}),
            core[3]: features({"notesTop":[{"noteId":74}]}),
            other[0]: features({}),
            other[1]: features({"descriptiveTags":[{"id":"bold","weight":3}]}),
            other[2]: features({"notesTop":[{"noteId":139}], "mainAccords":[{"name":"citrus","strength":100}]}),
            other[3]: features({"notesTop":[{"noteId":74}]}),
            # other[4] is absent entirely.
        }
        result = match(self.profile, data, items)
        scores = {s["pid"]:s["score"] for s in result["perfumes"]}
        for pid in (core[2], other[0], other[1], other[4]):
            self.assertIsNone(scores[pid])
        self.assertEqual(scores[other[2]], 0.)
        self.assertEqual(scores[other[3]], .75)
        # Internal neutral imputation and pack ranking have not changed.
        self.assertAlmostEqual(result["score"], pack_score([1., 0., .5, .75]))

    def test_random_forms(self):
        rng=random.Random(7)
        for _ in range(100):
            qs=random_questions()
            profile=build_profile(qs,{str(q["question_id"]):rng.choice(q["options"])["value"] for q in qs})
            result=match(profile,self.data,self.items,rng=rng)
            self.assertIn(result["gender"],profile["filters"]["allowed_pack_genders"])
            self.assertEqual(len(result["perfumes"]),10)
            self.assertEqual(len({s["pid"] for s in result["perfumes"]}),10)


if __name__ == "__main__":
    unittest.main()
