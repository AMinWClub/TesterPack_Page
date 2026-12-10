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
