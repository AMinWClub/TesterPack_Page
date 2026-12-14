"""Opt-in actual MongoDB tests. Only an isolated temporary database is written."""
import asyncio
import copy
import os
import unittest
from collections import Counter
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from app.services.questionnaire.bank import BANK_PATHS, LEGACY_BANK, QuestionnaireError, Schedule, read_bank


@unittest.skipUnless(os.getenv('TESTER_RUN_QUESTIONNAIRE_INTEGRATION') == '1',
                     'Set TESTER_RUN_QUESTIONNAIRE_INTEGRATION=1 for isolated MongoDB tests')
class QuestionnaireMongoTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from bson import ObjectId
        from pymongo import AsyncMongoClient
        from app.config import MONGODB_URI, MONGODB_TIMEOUT_MS, MONGODB_DB_NAME
        from app.services.questionnaire import repository
        self.repo, self.ObjectId = repository, ObjectId
        self.client = AsyncMongoClient(MONGODB_URI, serverSelectionTimeoutMS=MONGODB_TIMEOUT_MS,
                                       timeoutMS=MONGODB_TIMEOUT_MS, tz_aware=True)
        self.addAsyncCleanup(self.client.close)
        name = 'tester_questionnaire_it_' + uuid4().hex
        self.assertNotEqual(name, MONGODB_DB_NAME)
        self.db = self.client[name]
        self.assertEqual(await self.db.list_collection_names(), [])
        self.addAsyncCleanup(self.client.drop_database, name)
        self.rows = read_bank(LEGACY_BANK)

    async def test_import_immutable_versions(self):
        self.assertTrue((await self.repo.import_bank(self.db, self.rows, 1))['created'])
        self.assertFalse((await self.repo.import_bank(self.db, list(reversed(self.rows)), 1))['created'])
        changed = copy.deepcopy(self.rows)
        changed[0]['question'] += '!'
        with self.assertRaises(QuestionnaireError):
            await self.repo.import_bank(self.db, changed, 1)
        self.assertTrue((await self.repo.import_bank(self.db, changed, 5))['created'])
        self.assertEqual(await self.db[self.repo.BANKS].count_documents({}), 2)

    async def test_publishing_a_new_bank_keeps_prior_assignments_and_upgrades_new_ones(self):
        await self.repo.import_bank(self.db, read_bank(BANK_PATHS[2]), 2)
        old_order = self.ObjectId()
        await self.repo.get_or_assign(self.db, old_order)
        old = await self.repo.get_assignment(self.db, old_order)
        self.assertEqual(old['questionnaire_version'], 2)
        self.assertEqual(old['sequence'], 1)
        self.assertTrue((await self.repo.import_bank(self.db, read_bank(BANK_PATHS[3]), 3))['created'])
        self.assertEqual(await self.repo.get_or_assign(self.db, old_order), old)
        self.assertEqual(await self.repo.get_assignment(self.db, old_order), old)
        new_orders = [await self.repo.get_or_assign(self.db, self.ObjectId()) for _ in range(4)]
        self.assertEqual([row['questionnaire_version'] for row in new_orders], [3] * 4)
        self.assertEqual([row['sequence'] for row in new_orders], [1, 2, 3, 4])
        family = next(q for q in new_orders[-1]['questions'] if q['question_id'] == 851)
        self.assertIn('aromatic', [o['value'] for o in family['options']])
        await self.repo.import_bank(self.db, read_bank(BANK_PATHS[4]), 4)
        v4 = await self.repo.get_or_assign(self.db, self.ObjectId())
        self.assertEqual(v4['questionnaire_version'], 4)
        self.assertEqual(v4['sequence'], 1)
        self.assertIn(861, v4['question_ids'])
        self.assertEqual(await self.repo.get_or_assign(self.db, old_order), old)
        reloaded = await self.repo.get_or_assign(self.db, new_orders[-1]['order_id'])
        self.assertEqual(reloaded['questionnaire_version'], 3)
        self.assertEqual(reloaded['question_ids'], new_orders[-1]['question_ids'])

    async def test_concurrency_no_gaps_and_stable_assignment(self):
        await self.repo.import_bank(self.db, self.rows, 1)
        orders = [self.ObjectId() for _ in range(42)]
        # Repeated requests for each order, with different orders competing concurrently.
        results = []
        for start in range(0, len(orders), 7):
            chunk = orders[start:start+7]
            results.extend(await asyncio.gather(*(self.repo.get_or_assign(self.db, oid, 1) for oid in chunk * 3)))
        distinct = {}
        for row in results:
            oid = row['order_id']
            if oid in distinct:
                self.assertEqual(row['sequence'], distinct[oid]['sequence'])
                self.assertEqual(row['question_ids'], distinct[oid]['question_ids'])
            distinct[oid] = row
        self.assertEqual(sorted(x['sequence'] for x in distinct.values()), list(range(1, 43)))
        self.assertEqual(await self.db[self.repo.ASSIGNMENTS].count_documents({}), 42)
        self.assertEqual(await self.repo.get_or_assign(self.db, orders[0], 999), await self.repo.get_or_assign(self.db, orders[0]))
        counts = Counter(qid for row in distinct.values() for qid in row['question_ids'])
        report = await self.repo.distribution(self.db, 1)
        self.assertEqual(report['forms'], 42)
        for section in report['sections']:
            self.assertEqual(section['assigned'], 42 if section['section'] == 'personal_info' else 30)
            for q in section['questions']:
                self.assertEqual(q['assigned'], counts[q['question_id']])
        self.assertEqual((await self.repo.distribution(self.db, 1, since=datetime.now(timezone.utc)+timedelta(days=1)))['forms'], 0)

    async def test_missing_bank_or_index_cannot_allocate(self):
        with self.assertRaises(QuestionnaireError):
            await self.repo.get_or_assign(self.db, self.ObjectId(), 1)
        await self.repo.import_bank(self.db, self.rows, 1)
        await self.db[self.repo.ASSIGNMENTS].drop_index(self.repo.SEQUENCE_INDEX)
        with self.assertRaises(QuestionnaireError):
            await self.repo.get_or_assign(self.db, self.ObjectId(), 1)
        self.assertEqual(await self.db[self.repo.ASSIGNMENTS].count_documents({}), 0)
