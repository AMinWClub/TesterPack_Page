import copy
import unittest
from collections import Counter

from app.services.questionnaire.bank import BANK_PATHS, LEGACY_BANK, QuestionnaireError, fingerprint, read_bank
from app.services.questionnaire.anchors import AnchorSchedule, schedule_for
from app.services.questionnaire.mapping import build_profile, load_mapping, validate_mapping
from app.catalog_preview import random_questions


class MappingTests(unittest.TestCase):
    def setUp(self):
        self.rows = read_bank(BANK_PATHS[3])
        self.mapping = load_mapping(3)
        self.schedule = AnchorSchedule(self.rows, 3)

    def test_bank_and_mapping_version(self):
        self.assertEqual(len(self.rows), 39)
        self.assertEqual([o['value'] for o in self.rows[0]['options']], ['masculine', 'feminine', 'all'])
        self.assertEqual(len(read_bank(LEGACY_BANK)[0]['options']), 5)
        self.assertEqual(fingerprint(self.rows), self.mapping['source_sha256'])
        self.assertEqual(fingerprint(read_bank(LEGACY_BANK)), self.mapping['original_source_sha256'])
        self.assertEqual(schedule_for(read_bank(LEGACY_BANK), 1).question_ids(1), [131, 412, 512, 611, 712, 811])
        with self.assertRaises(QuestionnaireError):
            schedule_for(read_bank(LEGACY_BANK), 2)

    def test_validation_rejects_drift(self):
        for key, value in [('source_sha256', 'bad'), ('mapping_version', 'bad')]:
            with self.assertRaises(QuestionnaireError):
                validate_mapping({**self.mapping, key: value}, self.rows)
        changed = copy.deepcopy(self.mapping)
        changed['questions'][1]['options'][0]['signals'][0]['weight'] = 2
        with self.assertRaises(QuestionnaireError):
            validate_mapping(changed, self.rows)
        changed = copy.deepcopy(self.mapping)
        changed['questions'][0]['options'][0]['label'] = 'wrong'
        with self.assertRaises(QuestionnaireError):
            validate_mapping(changed, self.rows)
        self.mapping['questions'].clear()
        self.assertEqual(len(load_mapping(3)['questions']), 39)

    def test_balanced_anchors_and_free_slots(self):
        s = self.schedule
        counts = Counter(); a1_counts = Counter(); a2_counts = Counter(); free_counts = Counter()
        for i in range(10000):
            ids = s.question_ids(i + 1)
            self.assertEqual(ids[0], 131)
            self.assertEqual(len({s.by_id[q]['section'] for q in ids}), 6)
            section, free, _ = s.slots[i % 30]
            a1 = next(q for q in ids if q in s.anchor1)
            a2 = next(q for q in ids if s.by_id[q]['section'] == section)
            self.assertIn(a2, s.anchor2[section])
            a1_counts[a1] += 1; a2_counts[a2] += 1; counts[section] += 1
            for q in ids:
                if s.by_id[q]['section'] in free:
                    free_counts[q] += 1
            for group, c in [(s.anchor1, a1_counts), *[(g, a2_counts) for g in s.anchor2.values()], *[(g, free_counts) for g in s.groups.values()]]:
                self.assertLessEqual(max(c[q] for q in group) - min(c[q] for q in group), 1)
        self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)
        self.assertEqual(len({(section, free) for section, free, _ in s.slots}), 30)
        self.assertEqual(s.question_ids(10**12), AnchorSchedule(self.rows, 3).question_ids(10**12))

    def test_v4_replaces_first_displayed_indirect_question_exactly_once(self):
        latest = AnchorSchedule(read_bank(), 4)
        replacements = Counter()
        for sequence in range(1, 361):
            old = self.schedule.question_ids(sequence)
            expected = old.copy()
            index = next(i for i, qid in enumerate(old) if self.schedule.by_id[qid]['section'] in (
                'personality', 'visual_preferences', 'lifestyle'))
            expected[index] = 851 if 861 in old else 861
            replacements[expected[index]] += 1
            self.assertEqual(latest.question_ids(sequence), expected)
            self.assertEqual(len(set(expected)), 6)
        self.assertEqual(replacements, {861: 315, 851: 45})
        self.assertEqual(load_mapping(4)['questions'], self.mapping['questions'])

    def test_v4_profile_requires_dislike_question_and_preserves_signal(self):
        latest = AnchorSchedule(read_bank(), 4)
        ids = latest.question_ids(1)
        questions = [latest.by_id[qid] for qid in ids]
        answers = {str(q['question_id']): q['options'][0]['value'] for q in questions}
        profile = build_profile(questions, {**answers, '861': 'vanilla_gourmand'})
        self.assertEqual(profile['mapping_version'], 'draft-v4')
        self.assertIn(861, [signal['question_id'] for signal in profile['negative_signals']])
        old_ids = self.schedule.question_ids(1)
        old = [self.schedule.by_id[qid] for qid in old_ids]
        old_answers = {str(q['question_id']): q['options'][0]['value'] for q in old}
        with self.assertRaises(QuestionnaireError):
            build_profile(old, old_answers)

    def test_preview_anchors_and_no_mapping_leak(self):
        for _ in range(500):
            qs = random_questions()
            ids = [q['question_id'] for q in qs]
            self.assertEqual(ids[0], 131)
            self.assertEqual(len(set(ids)), 6)
            self.assertEqual(len({q['section'] for q in qs}), 5)
            self.assertIn(861, ids)
            self.assertTrue(set(ids) & set(self.schedule.anchor1))
            self.assertTrue(set(ids) & {qid for group in self.schedule.anchor2.values() for qid in group})
            self.assertTrue(all('signals' not in o for q in qs for o in q['options']))

    def test_profile_positive_negative_filter_and_raw(self):
        ids = [131, 881, 412, 521, 263, 611]
        qs = [self.schedule.by_id[q] for q in ids]
        answers = {'131': 'all', '881': 'oud', '412': 'confidence', '521': 'vanilla', '263': 'fixed_place', '611': 'pop'}
        p = build_profile(qs, answers, questionnaire_version=3)
        self.assertEqual(p['filters'], {'allowed_pack_genders': ['men', 'women']})
        self.assertEqual(len(p['positive_signals']), 2)
        self.assertEqual(p['negative_signals'][0]['values'], [114, 760])
        self.assertEqual(len(p['raw_answers']), 6)
        self.assertEqual(p['raw_answers'][1]['shown_options'], qs[1]['options'])
        self.assertEqual(p['mapping_version'], 'draft-v3')
        self.assertEqual(p['mapping_sha256'], fingerprint(self.mapping))
        with self.assertRaises(QuestionnaireError):
            build_profile(qs, {**answers, '131': 'unisex'}, questionnaire_version=3)
        with self.assertRaises(QuestionnaireError):
            build_profile(qs, {**answers, '999': 'x'}, questionnaire_version=3)
        with self.assertRaises(QuestionnaireError):
            build_profile(qs, answers, questionnaire_version=1)

    def test_every_option_extracts_exact_signals(self):
        # Test every option against valid six-question forms, independent of
        # allocation order. The engine must preserve rather than infer evidence.
        for q in self.mapping['questions']:
            if q['question_id'] == 131:
                ids = self.schedule.question_ids(1)
            else:
                others = [s for s in self.schedule.groups if s != q['section']][:4]
                ids = [131, q['question_id'], *(self.schedule.groups[s][0] for s in others)]
            qs = [self.schedule.by_id[qid] for qid in ids]
            for o in q['options']:
                answers = {str(x['question_id']): x['options'][0]['value'] for x in qs}
                answers[str(q['question_id'])] = o['value']
                p = build_profile(qs, answers, questionnaire_version=3)
                actual = [s for s in p['positive_signals'] + p['negative_signals'] if s['question_id'] == q['question_id']]
                self.assertEqual(actual, [{'question_id': q['question_id'], 'option_value': o['value'], **s} for s in o['signals']])

    def test_v3_adds_aromatic_and_both_orchid_preferences_without_changing_v2(self):
        previous = schedule_for(read_bank(BANK_PATHS[2]), 2)
        previous_mapping = load_mapping(2)
        additions = {851: ('aromatic', 'mainAccords', 'any_max', ['aromatic'], 'positive'),
                     871: ('orchid', 'notes', 'any_present', [154], 'positive'),
                     881: ('orchid', 'notes', 'any_present', [154], 'negative')}
        forms = [self.schedule.question_ids(seq) for seq in range(1, 9)]
        for before, after in zip(previous_mapping['questions'], self.mapping['questions'], strict=True):
            qid = before['question_id']
            if qid not in additions:
                self.assertEqual(before, after)
                continue
            value, field, mode, values, polarity = additions[qid]
            self.assertEqual(before, {**after, 'options': [o for o in after['options'] if o['value'] != value]})
            ids = next(ids for ids in forms if qid in ids)
            questions = [self.schedule.by_id[q] for q in ids]
            answers = {str(q['question_id']): q['options'][0]['value'] for q in questions}
            profile = build_profile(questions, {**answers, str(qid): value}, questionnaire_version=3)
            self.assertIn({'question_id': qid, 'option_value': value, 'field': field, 'mode': mode,
                           'values': values, 'polarity': polarity, 'weight': 1.0, 'evidence_level': 'strong'},
                          profile[polarity + '_signals'])
            old_questions = [previous.by_id[q] for q in ids]
            self.assertEqual(build_profile(old_questions, answers, questionnaire_version=2)['mapping_version'], 'draft-v2')
            with self.assertRaises(QuestionnaireError):
                build_profile(old_questions, {**answers, str(qid): value}, questionnaire_version=2)
