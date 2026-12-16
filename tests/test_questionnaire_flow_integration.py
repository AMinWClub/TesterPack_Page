"""Opt-in standalone MongoDB integration, using a UUID-named disposable DB."""
import asyncio
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app import selection_config, selections as service
from app.services.matcher.pack_matching import load_packs
from app.services.matcher.production_log import logger as matcher_logger
from app.services.questionnaire import repository
from app.services.questionnaire.bank import read_bank
from app.workers import tester_sms as worker
from tests import test_selections_integration as fixtures
from tests.test_selections import order


async def seed_pack_stock(db):
    pids = {slot['pid'] for pack in load_packs()['packs'] for slot in pack['slots']}
    await db.products_api.insert_many([
        {'pid': pid, 'name': f'Pack perfume {pid}', 'vol_idx': 1, 'variations': {'a': {'in_stock': True}}}
        for pid in sorted(pids)
    ])
    await db.fragrantica_products.insert_many([
        {'pid': pid, 'mainAccords': [{'name': 'woody', 'strength': 75}]}
        for pid in sorted(pids)
    ])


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
        await seed_pack_stock(self.db)
        status, body, _ = await self.call()
        self.assertEqual(status, 200)
        self.assertEqual(body['selection']['questionnaire']['version'], 4)
        self.assertIn(861, [q['question_id'] for q in body['selection']['questions']])
        for q in body['selection']['questions']:
            qid = q['question_id']
            await self.step('questionnaire/answer', question_id=qid, value='vanilla_gourmand' if qid == 861 else q['options'][0]['value'])
        result = await self.step('questionnaire/complete')
        self.assertEqual(result['flow_stage'], 'customer_selection')
        matcher = (await self.selection())['matcher']
        self.assertEqual(matcher['profile']['filters']['allowed_pack_genders'], ['men'])
        self.assertEqual(matcher['profile']['mapping_version'], 'draft-v4')
        self.assertIn(861, [s['question_id'] for s in matcher['profile']['negative_signals']])
        self.assertNotIn('profile', result['matcher'])
        self.assertNotIn('pack_score', result['matcher'])
        pids = matcher['selected_pids']
        self.assertEqual(len(pids), 3)
        self.assertEqual((await self.call('draft', revision=result['flow_revision'], pids=pids[:1]))[0], 422)
        await self.step('draft', pids=['4','5','6'])
        before = await self.stored_order()
        self.assertNotIn('recommended_products', before)
        self.assertEqual((await self.call('submit', pids=['4','5','6']))[0], 200)
        saved = await self.selection()
        self.assertEqual(saved['selected_pids'], pids + ['4','5','6'])
        self.assertEqual(saved['selection_breakdown'], {'matcher_pids': pids, 'customer_pids': ['4','5','6']})
        self.assertEqual(saved['matcher'], matcher)
        after = await self.stored_order()
        combined_names = matcher['selected_names'] + [p['name'] for p in self.rows[3:6]]
        self.assertEqual(saved['selected_names'], combined_names)
        self.assertEqual(after['recommended_products'], combined_names)
        self.assertEqual(set(after) - set(before), {'recommended_products', service.ORDER_MARKER, service.ORDER_WRITTEN_AT})
        self.assertEqual((after['state'], after['tester_gender']), ('not_seen', 'تستر انتخابی'))
        self.assertEqual((await self.call('submit', pids=['4','5','6']))[0], 200)
        self.assertEqual(await self.stored_order(), after)
        await self.db.products_api.update_many({'pid': {'$in': [*pids, 4, 5, 6]}}, {
            '$set': {'variations.a.in_stock': False, 'name': 'Changed after submission'},
        })
        status, context, _ = await self.call()
        self.assertEqual(status, 200)
        receipt = context['selection']
        self.assertEqual(receipt['selection_breakdown'], saved['selection_breakdown'])
        self.assertEqual(receipt['selected_pids'], saved['selected_pids'])
        self.assertEqual(receipt['selected_names'], combined_names)
        self.assertEqual(await self.stored_order(), after)

    async def test_pending_pack_replaces_purchased_match_and_preserves_other_choices(self):
        await seed_pack_stock(self.db)
        context = (await self.call())[1]['selection']
        for question in context['questions']:
            await self.step('questionnaire/answer', question_id=question['question_id'], value=question['options'][0]['value'])
        await self.step('questionnaire/complete')
        await self.step('draft', pids=['4', '5', '6'])
        before = await self.selection()
        original_matcher = before['matcher']
        bought, *retained = original_matcher['selected_pids']
        # Simulate a pending link created before the frozen history policy.
        await self.db[worker.SELECTIONS].update_one({'_id': before['_id']}, {'$unset': {'history_excluded_pids': ''}})
        # Historical tester blocks a saved matcher scent, and historical purchase
        # invalidates a customer draft. The current order stays unchanged.
        await self.db.preprocess_orders.insert_one(order(
            state='not_seen', product_id=[4], recommended_products=[original_matcher['selected_names'][0]]))

        results = await asyncio.gather(self.call(), self.call())
        self.assertEqual([result[0] for result in results], [200, 200])
        current = await self.selection()
        matcher = current['matcher']
        for _, body, _ in results:
            self.assertEqual(body['selection']['purchased_excluded_pids'], sorted([bought, '4']))
            self.assertEqual(body['selection']['matcher']['selected_pids'], matcher['selected_pids'])
        self.assertEqual(current['flow_revision'], before['flow_revision'] + 1)
        self.assertEqual(current['flow_stage'], 'customer_selection')
        self.assertEqual(current['questionnaire'], before['questionnaire'])
        self.assertEqual(current['customer']['selected_pids'], ['5', '6'])
        self.assertEqual(matcher['allocated_pack_id'], original_matcher['allocated_pack_id'])
        self.assertEqual(len(matcher['selected_pids']), 3)
        self.assertTrue(set(retained) <= set(matcher['selected_pids']))
        self.assertNotIn(bought, matcher['selected_pids'])
        self.assertIn(bought, {slot.get('replaced_pid') for slot in matcher['substitutions']})

        await self.step('draft', pids=['5', '6', '7'])
        status, body, _ = await self.call('submit', pids=['4', '5', '6'])
        self.assertEqual((status, body['detail']['code']), (422, 'purchased_product'))
        self.assertEqual((await self.call('submit', pids=['5', '6', '7']))[0], 200)
        saved = await self.selection()
        stored_order = await self.stored_order()
        self.assertEqual(saved['selected_pids'], matcher['selected_pids'] + ['5', '6', '7'])
        self.assertEqual(stored_order['recommended_products'], saved['selected_names'])
        self.assertEqual(stored_order.get('product_id'), self.source_order.get('product_id'))

    async def test_recovers_abandoned_matching_lease(self):
        context = (await self.call())[1]['selection']
        for question in context['questions']:
            await self.step('questionnaire/answer', question_id=question['question_id'], value=question['options'][0]['value'])
        revision = (await self.selection())['flow_revision']
        with self.assertLogs(matcher_logger, level='WARNING') as logs:
            status, response, _ = await self.call('questionnaire/complete', revision=revision)
        self.assertEqual((status, response['detail']['code']), (503, 'matcher_unavailable'))
        error = logs.records[-1]
        self.assertEqual((error.event, error.stage, error.exception_type),
                         ('matcher_execution_failed', 'scoring', 'PackDataError'))
        pending = await self.selection()
        self.assertNotIn('selected_pids', pending['matcher'])
        await self.db[worker.SELECTIONS].update_one({'_id': pending['_id']}, {
            '$set': {'matcher.lease': {'id': 'abandoned', 'expires_at': datetime.now(timezone.utc) - timedelta(seconds=1)}},
        })
        await seed_pack_stock(self.db)
        result = await self.step('match')
        self.assertEqual(result['flow_stage'], 'customer_selection')
        saved = await self.selection()
        self.assertEqual(saved['questionnaire'], pending['questionnaire'])
        self.assertNotIn('lease', saved['matcher'])
        self.assertEqual((await self.call('match', revision=pending['flow_revision']))[0], 200)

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
