import copy
import unittest
from collections import Counter
from itertools import combinations

from app.services.questionnaire.bank import LEGACY_BANK, GENDER_ID, SECTIONS, QuestionnaireError, Schedule, fingerprint, read_bank, validate_bank


class BankTests(unittest.TestCase):
    def setUp(self):
        self.rows = read_bank(LEGACY_BANK)
        self.schedule = Schedule(self.rows)

    def test_original_bank(self):
        self.assertEqual(len(self.rows), 39)
        self.assertEqual(self.rows[0]['question_id'], GENDER_ID)
        self.assertEqual(Counter(q['section'] for q in self.rows), dict(zip(
            ('personal_info', *SECTIONS), (1, 8, 3, 3, 4, 4, 8, 8))))
        self.assertEqual(fingerprint(self.rows), fingerprint(validate_bank(list(reversed(self.rows)))))
        self.assertEqual(sum('presentation' in q for q in self.rows), 3)

    def test_invalid_banks(self):
        cases = [[], self.rows[1:], self.rows + [self.rows[0]],
                 [q for q in self.rows if q['section'] != 'lifestyle']]
        for key, value in [('type', 'multiple_choice'), ('topic', ''), ('question_id', True),
                           ('section', 'unknown'), ('order', 2), ('options', [])]:
            rows = copy.deepcopy(self.rows)
            rows[0][key] = value
            cases.append(rows)
        rows = copy.deepcopy(self.rows)
        rows[0]['options'].append(rows[0]['options'][0])
        cases.append(rows)
        for rows in cases:
            with self.subTest(rows=len(rows)), self.assertRaises(QuestionnaireError):
                validate_bank(rows)

    def test_distribution_all_prefixes(self):
        section_counts = Counter()
        question_counts = Counter()
        for i in range(1, 10001):
            ids = self.schedule.question_ids(i)
            self.assertEqual(len(ids), 6)
            self.assertEqual(ids[0], GENDER_ID)
            sections = [self.schedule.by_id[q]['section'] for q in ids[1:]]
            self.assertEqual(len(set(sections)), 5)
            section_counts.update(sections)
            question_counts.update(ids)
            section_totals = [section_counts[s] for s in SECTIONS]
            self.assertLessEqual(max(section_totals) - min(section_totals), 2)
            if i % 7 == 0:
                self.assertEqual(set(section_totals), {i * 5 // 7})
            for group in self.schedule.groups.values():
                values = [question_counts[qid] for qid in group]
                self.assertLessEqual(max(values) - min(values), 1)
        self.assertEqual(question_counts[GENDER_ID], 10000)
        self.assertEqual(sum(question_counts.values()), 60000)

    def test_all_section_combinations(self):
        expected = {frozenset(x) for x in combinations(SECTIONS, 5)}
        for start in (1, 22, 43):
            actual = {frozenset(self.schedule.by_id[q]['section'] for q in self.schedule.question_ids(i)[1:])
                      for i in range(start, start + 21)}
            self.assertEqual(actual, expected)

    def test_stability_and_invalid_sequence(self):
        for i in (1, 5, 21, 10000, 10**12):
            self.assertEqual(self.schedule.question_ids(i), Schedule(self.rows).question_ids(i))
        for i in (0, -1, True, 1.2, None):
            with self.assertRaises(QuestionnaireError):
                self.schedule.question_ids(i)
