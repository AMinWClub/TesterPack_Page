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
                                         for v in ('feminine', 'masculine')))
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
        self.assertEqual(data['profile']['filters']['allowed_pack_genders'], ['men'])
        self.assertNotIn('profile', (await self.call())[1]['selection']['matcher'])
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

    async def test_targeted_catalog_validation_keeps_exact_rules(self):
        products = self.db.products_api
        # Cover both representations, leading zeros, excluded ranks and stock.
        await products.insert_one({'pid': '001', 'name': 'Leading zero', 'vol_idx': 1,
                                   'variations': {'a': {'in_stock': True}}})
        self.assertEqual(await service.product_names(self.db, ['2', '001', '1']),
                         [self.rows[1]['name'], 'Leading zero', self.rows[0]['name']])
        from app.catalog import eligible_products
        allowed = {str(row['pid']) for row in await eligible_products(self.db)}
        for pid in ('506', '507', '508', '509', '510'):
            if pid in allowed:
                self.assertEqual(await service.product_names(self.db, [pid]), [self.rows[int(pid)-1]['name']])
            else:
                with self.assertRaises(service.HTTPException) as ctx:
                    await service.product_names(self.db, [pid])
                self.assertEqual(ctx.exception.detail['code'], 'products_unavailable')
        await products.update_one({'pid': 2}, {'$set': {'variations.a.in_stock': False}})
        await products.update_one({'pid': 3}, {'$set': {'name': 'شخصی'}})
        for pid in ('2', '3'):
            with self.assertRaises(service.HTTPException) as ctx:
                await service.product_names(self.db, [pid])
            self.assertEqual(ctx.exception.detail['code'], 'products_unavailable')
        await products.insert_one({'pid': '1', 'name': 'Duplicate canonical PID', 'vol_idx': 1,
                                   'variations': {'a': {'in_stock': True}}})
        with self.assertRaises(service.HTTPException) as ctx:
            await service.product_names(self.db, ['1'])
        self.assertEqual(ctx.exception.detail['code'], 'invalid_products')
