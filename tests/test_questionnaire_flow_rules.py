import unittest
from app.services.questionnaire.bank import Schedule, read_bank
from app.services.questionnaire.flow_rules import split_capacity, valid_answer, complete_answers


class FlowRulesTests(unittest.TestCase):
    def test_all_supported_capacities(self):
        for total in range(1, 499):
            customer, matcher = split_capacity(total)
            self.assertEqual(customer + matcher, total)
            self.assertIn(customer - matcher, (0, 1))
        for bad in (None, True, 0, -1, 499, '6', 6.0):
            with self.assertRaises(ValueError):
                split_capacity(bad)

    def test_only_assigned_questions_and_valid_options(self):
        schedule = Schedule(read_bank())
        ids = schedule.question_ids(1)
        questions = [schedule.by_id[qid] for qid in ids]
        answers = {str(q['question_id']): {'value': q['options'][0]['value']} for q in questions}
        self.assertTrue(complete_answers(questions, answers))
        self.assertTrue(valid_answer(questions, 131, 'feminine'))
        for qid, val in [(131, 'invalid'), (True, 'feminine'), ('131', 'feminine'), (131, ['feminine']), (999, 'feminine')]:
            self.assertFalse(valid_answer(questions, qid, val))
        for bad in ({}, {**answers, '999': {'value': 'other'}}, {**answers, '131': {'value': 'invalid'}}, {**answers, '131': []}):
            self.assertFalse(complete_answers(questions, bad))
