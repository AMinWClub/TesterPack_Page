"""Synthetic flow tests using the existing in-memory selection fixtures."""
import asyncio
import copy
import json
import unittest
from datetime import timedelta
from random import Random
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import selection_config, selections as service
from app.services.matcher.pack_allocation import VERSION as ALLOCATION_VERSION
from app.services.matcher.pack_matching import load_packs
from app.services.matcher.production_log import logger as matcher_logger
from app.services.questionnaire import flow
from app.services.questionnaire.bank import BANK_PATHS, read_bank
from app.services.questionnaire.anchors import schedule_for
from app.workers import tester_sms as worker
from tests import test_selections as fixtures


class FlowTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.SelectionTests.asyncSetUp
    call = fixtures.SelectionTests.call
    stored_order = fixtures.SelectionTests.stored_order
    selection = fixtures.SelectionTests.selection
    freeze_window = fixtures.SelectionTests.freeze_window

    def enable_v2(self, total=6, bank_version=1, sequence=1):
        customer, matcher = flow.split_capacity(total)
        self.selection.update(flow_version=2, flow_stage='not_started', flow_revision=0,
                              required_count=total, customer_count=customer, matcher_count=matcher)
        schedule = schedule_for(read_bank(BANK_PATHS[bank_version]), bank_version)
        ids = schedule.question_ids(sequence)
        form = {'questionnaire_version': bank_version, 'question_ids': ids, 'questions': [schedule.by_id[q] for q in ids]}
        for method in ('get_or_assign', 'get_assignment'):
            p = patch.object(flow, method, new_callable=AsyncMock, return_value=form)
            setattr(self, method, p.start())
            self.addCleanup(p.stop)
        return form

    async def step(self, path, **fields):
        status, body, _ = await self.call(path, revision=self.selection['flow_revision'], **fields)
        self.assertEqual(status, 200, body)
        return body['selection']

    async def complete_form(self, form):
        for question in form['questions']:
            await self.step('questionnaire/answer', question_id=question['question_id'], value=question['options'][0]['value'])
        return await self.step('questionnaire/complete')

    async def test_new_v1_open_once_no_assignment(self):
        self.selection['flow_version'] = 1
        self.stored_order['product_id'] = [int(self.pids[0])]
        self.assertNotIn('opened_at', self.selection)
        with patch.object(flow, 'get_or_assign', new_callable=AsyncMock) as allocate:
            self.assertEqual((await self.call())[0], 200)
            opened = self.selection['opened_at']
            self.assertEqual((await self.call())[0], 200)
            allocate.assert_not_awaited()
        self.assertEqual(self.selection['opened_at'], opened)
        self.assertEqual((await self.call('submit', pids=self.pids))[0], 422)
        allowed = self.pids[1:] + [str(len(self.pids) + 1)]
        self.assertEqual((await self.call('submit', pids=allowed))[0], 200)

    async def test_open_late_without_form(self):
        self.enable_v2()
        self.freeze_window()
        self.clock += timedelta(minutes=31)
        self.stored_order['state'] = 'not_seen'
        self.assertEqual((await self.call())[1]['selection']['availability'], 'expired')
        self.assertIn('opened_at', self.selection)
        self.get_or_assign.assert_not_awaited()
        self.assertNotIn('questionnaire', self.selection)

    async def test_full_flow_and_receipt(self):
        form = self.enable_v2(7)
        self.assertNotIn('opened_at', self.selection)
        self.get_or_assign.assert_not_awaited()
        self.assertEqual((await self.call())[0], 200)
        self.assertEqual((await self.call())[1]['selection']['questions'], form['questions'])
        self.get_or_assign.assert_awaited_once()
        self.assertEqual((await self.call('submit', pids=['1', '2', '3', '4']))[0], 409)
        self.assertEqual((await self.call('questionnaire/complete', revision=self.selection['flow_revision']))[0], 422)
        self.assertEqual((await self.call('questionnaire/answer', revision=self.selection['flow_revision'], question_id=131, value='bad'))[0], 422)
        await self.step('questionnaire/answer', question_id=131, value='feminine')
        self.assertEqual(self.selection['questionnaire']['answers']['131']['value'], 'feminine')
        self.assertEqual((await self.call('questionnaire/answer', revision=1, question_id=131, value='unisex'))[0], 409)
        result = await self.complete_form(form)
        self.assertEqual(result['flow_stage'], 'matching')
        self.assertEqual((await self.call('questionnaire/answer', revision=self.selection['flow_revision'], question_id=131, value='unisex'))[0], 409)
        data = await flow.matcher_input(self.db, self.config, self.token, self.selection['flow_revision'])
        self.assertEqual(data['required_count'], 3)
        self.assertEqual(len(data['answers']), 6)
        # This is a trusted synthetic result, not a real matcher or public route.
        await flow.store_matcher_result(self.db, self.config, self.token, data['flow_revision'],
            answer_revision=data['answer_revision'], version='test-fixture', pids=['1', '2', '3'],
            metadata={'excluded_alias_pids': ['8']})
        self.assertEqual((await self.call('draft', revision=self.selection['flow_revision'], pids=['1']))[0], 422)
        self.assertEqual((await self.call('draft', revision=self.selection['flow_revision'], pids=['8']))[0], 422)
        await self.step('draft', pids=['4'])
        self.assertNotIn('recommended_products', self.stored_order)
        self.assertEqual((await self.call())[1]['selection']['customer']['selected_pids'], ['4'])
        await self.step('draft', pids=['4', '5', '6', '7'])
        self.assertEqual(self.selection['flow_stage'], 'confirmation')
        await self.step('draft', pids=['4'])
        self.assertEqual(self.selection['flow_stage'], 'customer_selection')
        await self.step('draft', pids=['4', '5', '6', '7'])
        self.assertEqual((await self.call('submit', pids=['4', '5', '6', '8']))[0], 409)
        self.fresh_catalog.return_value = self.rows[1:]
        self.assertEqual((await self.call('submit', pids=['4', '5', '6', '7']))[0], 409)
        self.assertNotIn('recommended_products', self.stored_order)
        self.fresh_catalog.return_value = self.rows
        self.assertEqual((await self.call('submit', pids=['4', '5', '6', '7']))[0], 200)
        self.assertEqual(self.selection['flow_stage'], 'completed')
        self.assertEqual(self.selection['selection_breakdown'], {'matcher_pids': ['1','2','3'], 'customer_pids': ['4','5','6','7']})
        self.assertEqual(self.stored_order['recommended_products'], [r['name'] for r in self.rows[:7]])
        self.assertNotIn('selection_breakdown', self.stored_order)
        before = copy.deepcopy(self.stored_order)
        self.assertEqual((await self.call('submit', pids=['4', '5', '6', '7']))[0], 200)
        self.assertEqual(self.stored_order, before)

    async def test_expired_answer_preserves_saved_data(self):
        self.enable_v2()
        self.assertEqual((await self.call())[0], 200)
        await self.step('questionnaire/answer', question_id=131, value='feminine')
        self.freeze_window()
        self.clock += timedelta(minutes=31)
        self.assertEqual((await self.call('questionnaire/answer', revision=self.selection['flow_revision'], question_id=131, value='unisex'))[0], 410)
        self.assertEqual(self.selection['questionnaire']['answers']['131']['value'], 'feminine')
        self.assertNotIn('recommended_products', self.stored_order)

    async def test_new_link_stamps_frozen_flow_and_no_open(self):
        db = fixtures.FakeDatabase([])
        oid = fixtures.ObjectId()
        with patch.object(selection_config, 'TESTER_SELECTION_FLOW_VERSION', 2), patch.object(selection_config, 'TESTER_SELECTION_COUNT', 7):
            await worker.ensure_selection(db[worker.SELECTIONS], oid, self.config)
        saved = copy.deepcopy(db[worker.SELECTIONS].documents[0])
        self.assertEqual((saved['flow_version'], saved['customer_count'], saved['matcher_count']), (2, 4, 3))
        self.assertNotIn('opened_at', saved)
        self.assertNotIn('questionnaire', saved)
        with patch.object(selection_config, 'TESTER_SELECTION_FLOW_VERSION', 1), patch.object(selection_config, 'TESTER_SELECTION_COUNT', 6):
            await worker.ensure_selection(db[worker.SELECTIONS], oid, self.config)
        self.assertEqual(db[worker.SELECTIONS].documents[0], saved)

    async def test_answer_reuses_form_but_rechecks_fresh_context(self):
        form = self.enable_v2()
        self.assertEqual((await self.call())[0], 200)
        self.get_assignment.reset_mock()
        with patch.object(service, 'linked_order', wraps=service.linked_order) as linked, \
                patch.object(service, 'link_window', wraps=service.link_window) as window:
            result = await self.step('questionnaire/answer', question_id=131, value='feminine')
        self.get_assignment.assert_awaited_once_with(self.db, self.selection['order_id'])
        self.assertEqual(linked.await_count, 2)
        self.assertEqual(window.await_count, 2)
        self.assertEqual(result['questions'], form['questions'])
        self.assertEqual(result['questionnaire']['answers']['131']['value'], 'feminine')
        self.assertEqual(result['flow_revision'], self.selection['flow_revision'])
        before = copy.deepcopy(self.selection)
        await self.step('questionnaire/answer', question_id=131, value='feminine')
        self.assertEqual(self.selection, before)

    async def test_answer_response_rechecks_expiration_after_successful_write(self):
        self.enable_v2()
        self.freeze_window()
        self.assertEqual((await self.call())[0], 200)
        original = flow.write_step

        async def write_then_expire(*args, **kwargs):
            saved = await original(*args, **kwargs)
            self.clock += timedelta(minutes=31)
            return saved

        with patch.object(flow, 'write_step', side_effect=write_then_expire):
            result = await self.step('questionnaire/answer', question_id=131, value='feminine')
        self.assertEqual(result['availability'], 'expired')
        self.assertEqual(result['remaining_seconds'], 0)
        self.assertNotIn('questions', result)
        self.assertEqual(self.selection['questionnaire']['answers']['131']['value'], 'feminine')
        self.assertNotIn('recommended_products', self.stored_order)

    async def test_anchored_profile_internal_and_preserved(self):
        form = self.enable_v2(bank_version=2)
        self.assertEqual((await self.call())[0], 200)
        with patch.object(flow, 'run_match', side_effect=service.HTTPException(503, {'code': 'pack_unavailable'})):
            for question in form['questions']:
                await self.step('questionnaire/answer', question_id=question['question_id'], value=question['options'][0]['value'])
            self.assertEqual((await self.call('questionnaire/complete', revision=self.selection['flow_revision']))[0], 503)
        result = (await self.call())[1]['selection']
        self.assertNotIn('profile', result['matcher'])
        stored = copy.deepcopy(self.selection['matcher']['profile'])
        self.assertEqual(stored['filters']['allowed_pack_genders'], ['men'])
        data = await flow.matcher_input(self.db, self.config, self.token, self.selection['flow_revision'])
        self.assertEqual(data['profile'], stored)
        await flow.store_matcher_result(self.db, self.config, self.token, data['flow_revision'],
            answer_revision=data['answer_revision'], version='test-only', pids=['1','2','3'])
        self.assertEqual(self.selection['matcher']['profile'], stored)
        self.assertNotIn('profile', (await self.call())[1]['selection']['matcher'])

    def production_stock(self):
        return [{'pid': pid, 'name': f'Test {pid}'} for pid in sorted({
            slot['pid'] for pack in load_packs()['packs'] for slot in pack['slots']
        })]

    async def test_v3_aromatic_option_reaches_live_matcher_from_saved_answers(self):
        form = self.enable_v2(bank_version=3, sequence=4)
        context = (await self.call())[1]['selection']
        question = next(q for q in context['questions'] if q['question_id'] == 851)
        self.assertIn('aromatic', [o['value'] for o in question['options']])
        self.assertEqual(context['questionnaire']['version'], 3)
        for q in form['questions']:
            await self.step('questionnaire/answer', question_id=q['question_id'],
                            value='aromatic' if q['question_id'] == 851 else q['options'][0]['value'])
        stock = self.production_stock()
        self.fresh_catalog.return_value = stock
        target = next(p for p in load_packs()['packs'] if p['pack_id'] == 'M04')
        pids = {s['pid'] for s in target['slots'] if s['band'] == 'core'}
        features = {row['pid']: {'mainAccords': {'aromatic' if row['pid'] in pids else 'woody': 1}} for row in stock}
        with patch.object(flow, 'PackCatalog', return_value=SimpleNamespace(get=AsyncMock(return_value=features))):
            result = await self.step('questionnaire/complete')
        self.assertEqual(result['flow_stage'], 'customer_selection')
        matcher = self.selection['matcher']
        self.assertEqual(matcher['profile']['mapping_version'], 'draft-v3')
        self.assertIn(['aromatic'], [signal['values'] for signal in matcher['profile']['positive_signals']])
        self.assertEqual(matcher['allocated_pack_id'], 'M04')

    async def test_failed_production_match_retries_concurrently_and_keeps_result(self):
        form = self.enable_v2(6, bank_version=2)
        stock = self.production_stock()
        features = {row['pid']: {'accord': {'woody': 1}} for row in stock}
        cache = SimpleNamespace(get=AsyncMock(return_value=features))
        entered, resume = asyncio.Event(), asyncio.Event()

        async def hold_features():
            entered.set()
            await resume.wait()
            return features

        self.assertEqual((await self.call())[0], 200)
        for question in form['questions']:
            await self.step('questionnaire/answer', question_id=question['question_id'], value=question['options'][0]['value'])
        self.fresh_catalog.return_value = []
        with self.assertLogs(matcher_logger, level='INFO') as logs, patch.object(flow, 'PackCatalog', return_value=cache):
            failure = await self.call('questionnaire/complete', revision=self.selection['flow_revision'])
            self.assertEqual((failure[0], failure[1]['detail']['code']), (503, 'pack_unavailable'))
            revision = self.selection['flow_revision']
            pending = copy.deepcopy(self.selection['matcher'])
            saved_form = copy.deepcopy(self.selection['questionnaire'])
            self.assertNotIn('selected_pids', pending)
            self.assertNotIn('lease', pending)
            self.assertIn('profile', pending)
            self.selection['matcher']['lease'] = {
                'id': 'abandoned-lease', 'expires_at': saved_form['completed_at'] - timedelta(seconds=1),
            }
            self.fresh_catalog.return_value = stock
            cache.get.side_effect = hold_features
            winner = asyncio.create_task(self.call('match', revision=revision))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                concurrent = await self.call('match', revision=revision)
                self.assertEqual((concurrent[0], concurrent[1]['detail']['code']), (409, 'matching_in_progress'))
            finally:
                resume.set()
            status, body, _ = await winner
            self.assertEqual(status, 200, body)
            stored = copy.deepcopy(self.selection['matcher'])
            self.assertEqual(self.selection['questionnaire'], saved_form)
            self.assertEqual(stored['profile'], pending['profile'])
            self.assertEqual(stored['answer_revision'], saved_form['revision'])
            self.assertEqual(stored['version'], 'pack-matcher-v1.2')
            self.assertEqual(stored['allocation_version'], ALLOCATION_VERSION)
            self.assertEqual(stored['mapping_sha256'], stored['profile']['mapping_sha256'])
            self.assertEqual(len(stored['pack_sha256']), 64)
            self.assertEqual(stored['selected_pids'], [row['pid'] for row in stored['allocations']])
            self.assertEqual(len(stored['selected_pids']), 3)
            self.assertTrue(stored['allocated_pack_id'].startswith('M'))
            for key in ('mapping_version', 'pack_version', 'matched_pack_id', 'pack_score', 'fallback',
                        'fallback_reasons', 'informative_signal_count', 'effective_group_count', 'completed_at', 'substitutions'):
                self.assertIn(key, stored)
            self.assertFalse({'ranking', 'perfume_scores', 'lease'} & stored.keys())
            self.assertEqual(set(body['selection']['matcher']),
                             {'status', 'selected_pids', 'selected_names', 'completed_at', 'excluded_alias_pids'})
            self.assertEqual(body['selection']['flow_stage'], 'customer_selection')
            self.assertEqual((await self.call('match', revision=revision))[0], 200)
            self.assertEqual((await self.call('questionnaire/complete', revision=revision - 1))[0], 200)
            self.assertEqual((await self.call())[0], 200)
            self.assertEqual(self.selection['matcher'], stored)
            self.assertEqual(cache.get.await_count, 2)

        self.assertIn('matcher_started', [record.event for record in logs.records])
        events = {record.event: record for record in logs.records}
        self.assertEqual(events['matcher_allocation_failed'].levelname, 'WARNING')
        self.assertEqual(events['matcher_allocation_failed'].error_code, 'pack_unavailable')
        self.assertEqual(events['matcher_allocation_failed'].exception_type, 'AllocationUnavailable')
        self.assertEqual(events['matcher_already_in_progress'].levelname, 'WARNING')
        self.assertIn('matcher_lease_acquired', events)
        self.assertIn('matcher_lease_recovered', events)
        success = events['matcher_completed']
        self.assertEqual(success.levelname, 'INFO')
        self.assertEqual(success.stage, 'customer_selection')
        self.assertEqual(success.selection_id, str(self.selection['_id']))
        self.assertEqual(success.required_capacity, 3)
        self.assertEqual(success.eligible_pack_count, 11)
        self.assertEqual(success.mapping_version, stored['mapping_version'])
        self.assertEqual(success.pack_version, stored['pack_version'])
        self.assertEqual(success.allocation_version, ALLOCATION_VERSION)
        self.assertEqual(success.informative_signal_count, stored['informative_signal_count'])
        self.assertEqual(success.effective_group_count, stored['effective_group_count'])
        self.assertEqual(success.substitution_count, len(stored['substitutions']))
        self.assertGreaterEqual(success.duration_ms, 0)
        self.assertIn('T', success.timestamp)
        self.assertEqual(json.loads(success.getMessage())['event'], success.event)
        self.assertEqual(sum(record.event == 'matcher_result_reused' for record in logs.records), 2)
        self.assertNotIn('abandoned-lease', '\n'.join(logs.output))

    async def test_stock_fallback_keeps_matched_pack_and_fills_shortfall(self):
        form = self.enable_v2(bank_version=2)
        await self.call()
        for question in form['questions']:
            value = 'feminine' if question['question_id'] == 131 else question['options'][0]['value']
            await self.step('questionnaire/answer', question_id=question['question_id'], value=value)
        stock = self.production_stock()
        alternate = next(pack for pack in load_packs()['packs'] if pack['pack_id'] == 'W08')
        core = [slot['pid'] for slot in alternate['slots'] if slot['band'] == 'core' and slot['pid'] != '7610']
        self.fresh_catalog.return_value = [row for row in stock if row['pid'] in {'7610', *core[:2]}]
        cache = SimpleNamespace(get=AsyncMock(return_value={row['pid']: {'accord': {'woody': 1}} for row in stock}))
        match = flow.pack_matching.match
        with self.assertLogs(matcher_logger, level='INFO') as logs, patch.object(flow, 'PackCatalog', return_value=cache), \
                patch.object(flow.pack_matching, 'match', side_effect=lambda *args, **kw: match(*args, **kw, rng=Random(1))):
            result = await self.step('questionnaire/complete')
        self.assertEqual(result['matcher']['excluded_alias_pids'], ['7608'])
        success = next(record for record in logs.records if record.event == 'matcher_completed')
        self.assertEqual(success.allocated_pack_id, success.matched_pack_id)
        self.assertEqual(self.selection['matcher']['matched_pack_id'], self.selection['matcher']['allocated_pack_id'])
        self.assertIn('matched_pack_shortfall', success.fallback_reasons)
        self.assertGreater(success.substitution_count, 0)
        self.assertFalse(any(record.event == 'matcher_alternative_allocated' for record in logs.records))

    async def test_purchased_perfume_is_replaced_inside_the_matched_pack(self):
        form = self.enable_v2(bank_version=2)
        self.stored_order['product_id'] = [' 7 ', None]
        self.db['preprocess_orders'].documents.append(fixtures.order(
            state='not_seen', product_id=[7608], recommended_products=['previous tester']))
        self.db['products_api'].documents.append({'pid': '19', 'name': 'previous tester'})
        pack = next(pack for pack in load_packs()['packs'] if pack['pack_id'] == 'W08')
        stock = self.production_stock()
        eligible = {'7610'} | {next(slot['pid'] for slot in pack['slots'] if slot['band'] == band and slot['pid'] != '7610')
                               for band in ('core', 'near', 'medium')}
        self.fresh_catalog.return_value = [row for row in stock if row['pid'] in eligible]
        cache = SimpleNamespace(get=AsyncMock(return_value={row['pid']: {'accord': {'woody': 1}} for row in stock}))
        match = flow.pack_matching.match
        await self.call()
        for question in form['questions']:
            value = 'feminine' if question['question_id'] == 131 else question['options'][0]['value']
            await self.step('questionnaire/answer', question_id=question['question_id'], value=value)
        with patch.object(flow, 'PackCatalog', return_value=cache), \
                patch.object(flow.pack_matching, 'match', side_effect=lambda *args, **kw: match(*args, **kw, rng=Random(1))):
            result = await self.step('questionnaire/complete')
        matcher = self.selection['matcher']
        self.assertEqual(matcher['allocated_pack_id'], matcher['matched_pack_id'])
        self.assertEqual(len(matcher['selected_pids']), 3)
        self.assertEqual(set(matcher['selected_pids']), eligible - {'7610'})
        self.assertEqual(result['purchased_excluded_pids'], ['19', '7', '7608', '7610'])
        status, body, _ = await self.call('draft', revision=result['flow_revision'], pids=['7'])
        self.assertEqual((status, body['detail']['code']), (422, 'purchased_product'))
        self.fresh_catalog.return_value += self.rows
        result = await self.step('draft', pids=['19'])
        self.assertEqual(result['customer']['selected_pids'], ['19'])
        self.assertEqual(result['purchased_excluded_pids'], ['7', '7608', '7610'])

    async def test_history_recovers_before_draft_and_customer_choice_is_accepted(self):
        form = self.enable_v2(6)
        await self.call()
        await self.complete_form(form)
        data = await flow.matcher_input(self.db, self.config, self.token, self.selection['flow_revision'])
        # The first context was fail-open; the optional snapshot write did not stick.
        with patch.object(flow, 'save_history_policy', new_callable=AsyncMock, return_value=set()), \
                patch.object(flow, 'excluded_pids', new_callable=AsyncMock, side_effect=RuntimeError('history unavailable')):
            result = await flow.store_matcher_result(self.db, self.config, self.token, data['flow_revision'],
                answer_revision=data['answer_revision'], version='test-fixture', pids=['1', '2', '3'])
        self.assertEqual(result['selection']['purchased_excluded_pids'], [])
        self.assertNotIn(flow.HISTORY_FIELD, self.selection)
        self.stored_order['product_id'] = [9]
        self.db['preprocess_orders'].documents.append(fixtures.order(
            state='not_seen', product_id=[4, 8], recommended_products=[self.rows[4]['name']]))
        self.db['products_api'].documents.extend(self.rows)
        result = await self.step('draft', pids=['4', '5', '6'])
        self.assertEqual(result['customer']['selected_pids'], ['4', '5', '6'])
        self.assertEqual(result['purchased_excluded_pids'], ['8', '9'])
        self.assertEqual(result['mandatory_excluded_pids'], ['9'])
        self.assertEqual((await self.call())[1]['selection']['customer']['selected_pids'], ['4', '5', '6'])
        for blocked in ('1', '9'):
            self.assertEqual((await self.call('draft', revision=self.selection['flow_revision'], pids=[blocked]))[0], 422)
        self.assertEqual((await self.call('submit', pids=['4', '5', '6']))[0], 200)
        self.assertEqual(self.selection['selected_pids'], ['1', '2', '3', '4', '5', '6'])

    async def test_unexpected_match_error_logs_only_safe_fields(self):
        form = self.enable_v2(bank_version=2)
        await self.call()
        for question in form['questions']:
            await self.step('questionnaire/answer', question_id=question['question_id'], value=question['options'][0]['value'])
        private_values = [self.token, self.stored_order['first_name'], self.stored_order['last_name'],
                          self.stored_order['phone'], 'mongodb://private:secret@db', 'private-answer', 'private-profile']
        cache = SimpleNamespace(get=AsyncMock(side_effect=RuntimeError(' '.join(private_values))))
        with self.assertLogs(matcher_logger, level='INFO') as logs, patch.object(flow, 'PackCatalog', return_value=cache):
            status, body, _ = await self.call('questionnaire/complete', revision=self.selection['flow_revision'])
        self.assertEqual((status, body['detail']['code']), (500, 'matcher_unexpected_error'))
        error = next(record for record in logs.records if record.event == 'matcher_execution_failed')
        self.assertEqual((error.stage, error.levelname, error.exception_type), ('scoring', 'ERROR', 'RuntimeError'))
        self.assertIsNone(error.exc_info)
        output = '\n'.join(logs.output)
        for value in private_values:
            self.assertNotIn(value.strip(), output)
        for record in logs.records:
            fields = json.loads(record.getMessage())
            self.assertFalse({'token', 'answers', 'profile', 'selected_pids', 'ranking', 'perfume_scores'} & fields.keys())

    async def test_zero_matcher_capacity_skips_production_match(self):
        form = self.enable_v2(1, bank_version=2)
        await self.call()
        with patch.object(flow, 'run_match', new_callable=AsyncMock) as match:
            result = await self.complete_form(form)
            match.assert_not_awaited()
        self.assertEqual(result['flow_stage'], 'customer_selection')
        self.assertEqual(result['matcher']['selected_pids'], [])
        self.assertIn('profile', self.selection['matcher'])
        await self.step('draft', pids=['1'])
        self.assertEqual((await self.call('submit', pids=['1']))[0], 200)

    async def test_match_rejects_client_data_and_expired_or_invalid_token(self):
        self.enable_v2(bank_version=2)
        self.assertEqual((await self.call('match', revision=0, pids=['1']))[0], 400)
        self.assertEqual((await self.call('match', token='Invalid', revision=0))[0], 400)
        self.freeze_window()
        self.clock += timedelta(minutes=31)
        self.assertEqual((await self.call('match', revision=0))[0], 410)

    async def test_new_only_capacity_limit_does_not_change_legacy(self):
        db = fixtures.FakeDatabase([])
        old_id = fixtures.ObjectId()
        with patch.object(selection_config, 'TESTER_SELECTION_FLOW_VERSION', 1), patch.object(selection_config, 'TESTER_SELECTION_COUNT', 22):
            await worker.ensure_selection(db[worker.SELECTIONS], old_id, self.config)
        with patch.object(selection_config, 'TESTER_SELECTION_FLOW_VERSION', 2), patch.object(selection_config, 'TESTER_SELECTION_COUNT', 22):
            await worker.ensure_selection(db[worker.SELECTIONS], old_id, self.config)
            with self.assertRaises(worker.WorkerConfigurationError):
                await worker.ensure_selection(db[worker.SELECTIONS], fixtures.ObjectId(), self.config)
        self.assertEqual(db[worker.SELECTIONS].documents[0]['required_count'], 22)
        self.assertEqual(len(db[worker.SELECTIONS].documents), 1)
        with patch.object(selection_config, 'TESTER_SELECTION_FLOW_VERSION', 2), patch.object(selection_config, 'TESTER_SELECTION_COUNT', 21):
            await worker.ensure_selection(db[worker.SELECTIONS], fixtures.ObjectId(), self.config)
        new = db[worker.SELECTIONS].documents[1]
        self.assertEqual((new['required_count'], new['customer_count'], new['matcher_count']), (21, 11, 10))
