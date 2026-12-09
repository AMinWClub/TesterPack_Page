"""Opt-in standalone MongoDB integration, using a UUID-named disposable DB."""
import asyncio
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app import selection_config, selections as service
from app.services.questionnaire import flow, repository
from app.services.questionnaire.bank import read_bank
from app.workers import tester_sms as worker
from tests import test_selections_integration as fixtures
from tests.test_selections import order


@unittest.skipUnless(os.getenv('TESTER_RUN_QUESTIONNAIRE_FLOW_INTEGRATION') == '1',
                     'Set TESTER_RUN_QUESTIONNAIRE_FLOW_INTEGRATION=1 for isolated MongoDB tests')
class FlowMongoTests(unittest.IsolatedAsyncioTestCase):
    new_client = fixtures.SelectionMongoTests.new_client
    cleanup = fixtures.SelectionMongoTests.cleanup
    call = fixtures.SelectionMongoTests.call
    stored_order = fixtures.SelectionMongoTests.stored_order
    selection = fixtures.SelectionMongoTests.selection

    async def asyncSetUp(self):
        await fixtures.SelectionMongoTests.asyncSetUp(self)
        await repository.import_bank(self.db, read_bank())
        # A real newly issued v2 link, not a migration of the legacy fixture.
        self.source_order = order()
        await self.db.preprocess_orders.insert_one(self.source_order)
        with patch.object(selection_config, 'TESTER_SELECTION_FLOW_VERSION', 2), patch.object(selection_config, 'TESTER_SELECTION_COUNT', 6):
            self.token = (await worker.ensure_selection(self.db[worker.SELECTIONS], self.source_order['_id'], self.config)).rsplit('/', 1)[1]
        await self.db[worker.NOTIFICATIONS].insert_one({'order_id': self.source_order['_id'], 'status': 'accepted',
            'accepted_at': datetime.now(timezone.utc) - timedelta(seconds=1)})

    async def step(self, action, **fields):
        status, result, _ = await self.call(action, revision=(await self.selection())['flow_revision'], **fields)
        self.assertEqual(status, 200, result)
        return result['selection']

    async def test_concurrent_first_open_and_concurrent_answers(self):
        self.assertNotIn('opened_at', await self.selection())
        self.assertEqual(await self.db[repository.ASSIGNMENTS].count_documents({}), 0)
        results = await asyncio.gather(self.call(), self.call())
        self.assertEqual([r[0] for r in results], [200, 200])
        self.assertEqual(results[0][1]['selection']['questions'], results[1][1]['selection']['questions'])
        self.assertEqual(await self.db[repository.ASSIGNMENTS].count_documents({}), 1)
        saved = await self.selection()
        self.assertIsInstance(saved['opened_at'], datetime)
        revision = saved['flow_revision']
        results = await asyncio.gather(*(self.call('questionnaire/answer', revision=revision, question_id=131, value=v)
                                         for v in ('feminine', 'unisex')))
        self.assertEqual(sorted(r[0] for r in results), [200, 409])
        await self.call()
        self.assertEqual((await self.selection())['opened_at'], saved['opened_at'])
        self.assertEqual((await self.selection())['questionnaire']['revision'], 1)
        self.assertNotIn('recommended_products', await self.stored_order())

    async def test_full_split_and_unchanged_order_write(self):
        status, body, _ = await self.call()
        self.assertEqual(status, 200)
        for q in body['selection']['questions']:
            await self.step('questionnaire/answer', question_id=q['question_id'], value=q['options'][0]['value'])
        await self.step('questionnaire/complete')
        data = await flow.matcher_input(self.db, self.config, self.token, (await self.selection())['flow_revision'])
        await flow.store_matcher_result(self.db, self.config, self.token, data['flow_revision'],
            answer_revision=data['answer_revision'], version='test-only', pids=['1','2','3'])
        await self.step('draft', pids=['4','5','6'])
        before = await self.stored_order()
        self.assertNotIn('recommended_products', before)
        self.assertEqual((await self.call('submit', pids=['4','5','6']))[0], 200)
        saved = await self.selection()
        self.assertEqual(saved['selected_pids'], ['1','2','3','4','5','6'])
        self.assertEqual(saved['selection_breakdown'], {'matcher_pids': ['1','2','3'], 'customer_pids': ['4','5','6']})
        after = await self.stored_order()
        self.assertEqual(after['recommended_products'], [p['name'] for p in self.rows[:6]])
        self.assertEqual(set(after) - set(before), {'recommended_products', service.ORDER_MARKER, service.ORDER_WRITTEN_AT})
        self.assertEqual((after['state'], after['tester_gender']), ('not_seen', 'تستر انتخابی'))
        self.assertEqual((await self.call('submit', pids=['4','5','6']))[0], 200)
        self.assertEqual(await self.stored_order(), after)
