"""Pure allocator and history regression tests using the real bundled matrix."""
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from collections import Counter
from app.services.auto_tester import (load_catalog, pick, quality, request_gender, HistoryMap,
    exclusions, AutoSelectionError, TARGETS, CONVERSION, REPEAT,
    frozen_names, AutoRelease, AUTO_FIELD, AUTO_TIME, VERSION, AUTO_GENDER_LABELS)


class AutoTesterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog=load_catalog()

    def test_real_matrix_and_commercial(self):
        c=self.catalog
        self.assertEqual(len(c.pids),475)
        self.assertEqual(c.canonical('7292'),'6086')
        self.assertEqual(c.distance('6086','6086'),0)
        self.assertEqual(c.distance('6086','5829'),c.distance('5829','6086'))
        self.assertGreater(len(c.commercial),100)

    def test_all_gender_quotas_and_distinct_commercial_roles(self):
        c=self.catalog
        for gender, target in TARGETS.items():
            with self.subTest(gender=gender):
                excluded=set(c.pids[::11]);pool=set(c.pids)-excluded
                pids,audit=pick(c,pool,gender,seed='test')
                self.assertEqual(len(set(pids)),10)
                self.assertFalse(excluded.intersection(pids))
                self.assertEqual(Counter(c.gender[p] for p in pids),Counter({g:n for g,n in target.items() if n}))
                cs={p for p in pids if CONVERSION in c.commercial.get(p,{})}
                rs={p for p in pids if REPEAT in c.commercial.get(p,{})}
                self.assertEqual((audit['conversion_quota'],audit['repeat_quota']),(3,3))
                self.assertGreaterEqual(len(cs),3); self.assertGreaterEqual(len(rs),3)
                self.assertGreaterEqual(len(cs|rs),6)
                self.assertEqual((pids,audit),pick(c,pool,gender,seed='test'))
                self.assertGreater(quality(c,pids),0)

    def test_commercial_degradation_and_shortage(self):
        c=self.catalog
        pool=[p for p in c.pids if p not in c.commercial]
        with self.assertRaisesRegex(AutoSelectionError,'insufficient_commercial_stock'):
            pick(c,pool,'mix',seed=1)
        commercial=next(p for p in c.pids if c.gender[p]=='men' and CONVERSION in c.commercial.get(p,{}) and REPEAT not in c.commercial.get(p,{}))
        pids,audit=pick(c,[*pool,commercial],'mix',seed=1)
        self.assertIn(commercial,pids)
        self.assertEqual((audit['conversion_quota'],audit['repeat_quota']),(1,0))
        with self.assertRaisesRegex(AutoSelectionError,'insufficient_gender_stock'):
            pick(c,pool[:3],'mix',seed=1)

    def test_history_aliases_names_legacy_and_cancelled(self):
        m=HistoryMap(self.catalog,[{'pid':7292,'name':'عطر يک'}, {'pid':'5829','name':'عطر دو'},
                                  {'pid':'old','name':'عطر دو'}, {'pid':'7608','name':'Other'}])
        current={'product_id':[7217]}
        history=[{'product_id':['old'],'recommended_products':['عطر یک']},
                 {'state':'cancelled','product_id':[7608],'recommended_products':['Other']}]
        self.assertEqual(exclusions(m,current,history),{'5896','6086','5829','old'})
        with self.assertRaisesRegex(AutoSelectionError,'unmapped_tester_history'):
            exclusions(m,current,[{'recommended_products':['unknown']}])

    def test_gender_labels(self):
        for name,value in [('female','women'),('تستر مردونه','men'),('میکس','mix'),('تستر ترکیبی','mix'),
                           ('تستر عطرهای مردانه','men'),('تستر عطرهای زنانه','women'),
                           ('تستر عطرهای میکس','mix'),('تستر عطرهای میکس ( هم زنانه هم مردانه )','mix'),(None,None)]:
            self.assertEqual(request_gender(name),value)
        with self.assertRaises(AutoSelectionError):request_gender('unexpected')
        for label in AUTO_GENDER_LABELS.values():
            with self.assertRaises(AutoSelectionError):request_gender(label)

    def test_auto_output_labels(self):
        self.assertEqual(AUTO_GENDER_LABELS, {
            'men':'تستر اتوماتیک مردانه', 'women':'تستر اتوماتیک زنانه', 'mix':'تستر اتوماتیک میکس'})


    def test_frozen_winner_revalidated_against_live_stock(self):
        c=self.catalog
        selected, audit=pick(c,c.pids,'mix',seed='frozen')
        names=[f'Name {p}' for p in selected]
        stock={p:[(p,n)] for p,n in zip(selected,names)}
        frozen={"algorithm":VERSION,"data_version":c.version,"requested_gender":"mix",
                "canonical_pids":selected,"pids":selected.copy(),"selected_names":names,**audit}
        self.assertEqual(frozen_names(c,stock,'mix','mix',frozen),names)
        stock.pop(selected[0])
        with self.assertRaisesRegex(AutoSelectionError,'no_longer_eligible'):
            frozen_names(c,stock,'mix','mix',frozen)
        with self.assertRaisesRegex(AutoSelectionError,'inconsistent_frozen'):
            frozen_names(c,stock,'mix','female',frozen)


class FrozenAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_freeze_upsert_only_sets_audit_on_existing_selection(self):
        from pymongo.collation import Collation
        service=AutoRelease(None)
        collection=SimpleNamespace(update_one=AsyncMock(),find_one=AsyncMock(return_value={AUTO_FIELD:{"winner":1}}))
        winner=await service.freeze(collection,'order-1',{"winner":1},collation=Collation('simple'))
        self.assertEqual(winner,{"winner":1})
        query, update=collection.update_one.call_args.args
        self.assertEqual(query,{"order_id":"order-1",AUTO_FIELD:{"$exists":False}})
        self.assertEqual(update["$set"],{AUTO_FIELD:{"winner":1}})
        self.assertEqual(update["$setOnInsert"]["status"],"auto_only")
        self.assertTrue(update["$setOnInsert"]["token_hash"].startswith('auto-only:'))
        self.assertNotIn('token_version',update["$setOnInsert"])
        self.assertTrue(collection.update_one.call_args.kwargs['upsert'])

    async def test_concurrent_freeze_reuses_first_winner(self):
        from pymongo.collation import Collation
        from pymongo.errors import DuplicateKeyError
        service=AutoRelease(None)
        collection=SimpleNamespace(update_one=AsyncMock(side_effect=DuplicateKeyError('duplicate')),
                                   find_one=AsyncMock(return_value={AUTO_FIELD:{"winner":1}}))
        winner=await service.freeze(collection,'order-1',{"winner":2},collation=Collation('simple'))
        self.assertEqual(winner,{"winner":1})
        collection.update_one.assert_awaited_once()

    async def test_sms_creation_race_attaches_audit_without_overwriting_flow(self):
        from pymongo.collation import Collation
        from pymongo.errors import DuplicateKeyError
        service=AutoRelease(None)
        collection=SimpleNamespace(update_one=AsyncMock(side_effect=[DuplicateKeyError('duplicate'),None]),
                                   find_one=AsyncMock(side_effect=[{}, {AUTO_FIELD:{"winner":1}}]))
        self.assertEqual(await service.freeze(collection,'order-1',{"winner":1},collation=Collation('simple')),{"winner":1})
        self.assertEqual(collection.update_one.call_args.args[1],{"$set":{AUTO_FIELD:{"winner":1}}})
        self.assertFalse(collection.update_one.call_args.kwargs.get('upsert',False))

    async def test_release_writes_only_timestamp_on_order_and_freezes_before_update(self):
        from pymongo.collation import Collation
        from pymongo.results import UpdateResult
        c=load_catalog()
        rows=[{"pid":p,"name":f"Name {p}"} for p in c.pids]
        current={"_id":"order-1","phone":"09123456789","product_id":[],"tester_gender":"mix"}
        orders=SimpleNamespace(find_one=AsyncMock(return_value=current),
            find=lambda *a,**kw:SimpleNamespace(to_list=AsyncMock(return_value=[])),
            update_one=AsyncMock(return_value=UpdateResult({"n":1,"nModified":1},True)),database={})
        orders.with_options=lambda **kw:orders
        service=AutoRelease(orders)
        service.get_mapping=AsyncMock(return_value=HistoryMap(c,rows))
        selections=SimpleNamespace(find_one=AsyncMock(return_value=None))
        service.selection_collection=AsyncMock(return_value=selections)
        async def freeze(_collection, order_id, audit, **kwargs):
            self.assertEqual(order_id,current["_id"])
            orders.update_one.assert_not_awaited()
            self.assertEqual(len(audit['selected_names']),10)
            return deepcopy(audit)
        service.freeze=AsyncMock(side_effect=freeze)
        with patch('app.catalog.eligible_products',new=AsyncMock(return_value=rows)):
            await service.release({"_id":current["_id"],"state":"pending"},collation=Collation('simple'))
        audit=service.freeze.call_args.args[2]
        write=orders.update_one.call_args.args[1]
        self.assertNotIn(AUTO_FIELD,write['$set'])
        self.assertEqual(write['$set']['recommended_products'],audit['selected_names'])
        self.assertEqual(write['$set']['state'],'not_seen')
        self.assertEqual(write['$set']['tester_gender'],'تستر اتوماتیک میکس')
        self.assertEqual(write['$currentDate'],{AUTO_TIME:True})



if __name__=='__main__':unittest.main()
