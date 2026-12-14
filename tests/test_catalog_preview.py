import json
import re
import unittest
from unittest.mock import patch

from app.catalog_preview import random_questions, render_preview
from app.services.matcher.pack_preview import PreviewRequest, profile_for
from app.services.questionnaire.anchors import AnchorSchedule
from app.services.questionnaire.bank import GENDER_ID, SECTIONS, read_bank


class CatalogPreviewTests(unittest.TestCase):
    def test_random_forms(self):
        bank = {q['question_id']: q for q in read_bank()}
        forms = set()
        for _ in range(500):
            questions = random_questions()
            self.assertEqual(len(questions), 6)
            self.assertEqual(questions[0]['question_id'], GENDER_ID)
            self.assertEqual(len({q['section'] for q in questions}), 5)
            self.assertTrue(all(q['section'] in SECTIONS for q in questions[1:]))
            self.assertTrue(all(bank[q['question_id']] == q for q in questions))
            forms.add(tuple(q['question_id'] for q in questions))
        self.assertGreater(len(forms), 1)

    def test_match_preview_accepts_latest_and_already_open_forms(self):
        for version in (3, 4):
            schedule = AnchorSchedule(read_bank(), version)
            ids = schedule.question_ids(1)
            answers = {str(qid): schedule.by_id[qid]['options'][0]['value'] for qid in ids}
            profile = profile_for(PreviewRequest(question_ids=ids, answers=answers))
            self.assertEqual(profile['questionnaire_version'], version)

    def test_render_capacity_and_safe_json(self):
        questions = random_questions()
        questions = [{**questions[0], 'question': '</script><img src=x>'}, *questions[1:]]
        with patch('app.catalog_preview.random_questions', return_value=questions):
            html = render_preview(7)
        self.assertIn('name="tester-selection-count" content="4"', html)
        self.assertIn('id="totalCount">۷</b>', html)
        self.assertIn('id="previewSelectionCount" hidden> · <b id="mobileCount">۰</b> از <span data-tester-count>۴</span>', html)
        self.assertIn('id="introMatcherCount">۳</span>', html)
        self.assertIn('id="introCustomerCount">۴</span>', html)
        self.assertNotIn('__CUSTOMER_COUNT', html)
        self.assertNotIn('__TOTAL_COUNT', html)
        self.assertNotIn('__PREVIEW_QUESTIONS__', html)
        raw = re.search(r'<script type="application/json" id="previewQuestions">(.*?)</script>', html).group(1)
        self.assertNotIn('<', raw)
        self.assertEqual(json.loads(raw), questions)

    def test_single_tester_intro_only_shows_customer_selection(self):
        html = render_preview(1)
        self.assertIn('id="introMatcherHint" hidden>', html)
        self.assertIn('id="introCustomerCount">۱</span> <span id="introCustomerUnit">عطر رو</span>', html)
