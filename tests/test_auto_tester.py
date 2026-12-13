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
        pids, audit = pick(c,pool,'mix',seed=1)
        self.assertEqual(len(pids), 10)
        self.assertEqual((audit['conversion_quota'],audit['repeat_quota']),(0,0))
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
        issues = Counter()
        actual = exclusions(m,current,[{'recommended_products':['unknown', 'عطر یک'], 'product_id':None},
                                        {'product_id': '5829', 'recommended_products':'Other'}], issues=issues)
        self.assertEqual(actual, {'5896','6086','5829','7608'})
        self.assertEqual(issues, Counter(unmapped_tester_history=1, invalid_purchase_history=2, invalid_tester_history=1))

    def test_diagnostics_locate_unmapped_history_without_raw_name(self):
        m=HistoryMap(self.catalog,[{'pid':'5829','name':'Known scent'}])
        with self.assertLogs('app.services.auto_tester', level='INFO') as logs:
            actual=exclusions(m, {'_id':'current-order','product_id':[]}, [
                {'_id':'old-order','recommended_products':['Known scent','Private unknown name']}])
        self.assertEqual(actual, {'5829'})
        output='\n'.join(logs.output)
        self.assertIn('order_id=current-order history_order_id=old-order field=recommended_products index=1 reason=unmapped_tester_history', output)
        self.assertNotIn('Private unknown name', output)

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


    async def test_unmapped_history_and_stock_do_not_abort_full_pack(self):
        from pymongo.collation import Collation
        from pymongo.results import UpdateResult
        c=load_catalog()
        rows=[{"pid":p,"name":f"Name {p}"} for p in c.pids]
        bought=c.pids[0]; previous=c.pids[1]; unavailable=c.pids[2]
        mapping=HistoryMap(c,[row for row in rows if row['pid']!=unavailable])
        for placeholder in (None, []):
            with self.subTest(placeholder=placeholder):
                current={"_id":"order-1","phone":"09123456789","product_id":[bought],
                         "tester_gender":"تستر عطرهای میکس", "recommended_products":placeholder}
                history=[{"recommended_products":["Unknown historical name",f"Name {previous}"]}]
                orders=SimpleNamespace(find_one=AsyncMock(return_value=current),
                    find=lambda *a,**kw:SimpleNamespace(to_list=AsyncMock(return_value=history)),
                    update_one=AsyncMock(return_value=UpdateResult({"n":1,"nModified":1},True)),database={})
                orders.with_options=lambda **kw:orders
                service=AutoRelease(orders)
                service.get_mapping=AsyncMock(return_value=mapping)
                service.selection_collection=AsyncMock(return_value=SimpleNamespace(find_one=AsyncMock(return_value=None)))
                async def freeze(_collection, order_id, audit, **kwargs):
                    self.assertFalse({bought,previous,unavailable}.intersection(audit['canonical_pids']))
                    return audit
                service.freeze=AsyncMock(side_effect=freeze)
                with patch('app.catalog.eligible_products',new=AsyncMock(return_value=rows)):
                    with self.assertLogs('app.services.auto_tester',level='WARNING') as logs:
                        result=await service.release({"_id":current["_id"],"state":"pending"},collation=Collation('simple'))
                self.assertEqual(result.modified_count,1)
                write=orders.update_one.call_args.args[1]
                self.assertEqual(len(write['$set']['recommended_products']),10)
                self.assertEqual(write['$set']['tester_gender'],'تستر اتوماتیک میکس')
                self.assertIn('history_items_ignored','\n'.join(logs.output))
                self.assertIn('stock_items_ignored','\n'.join(logs.output))


class FailOpenTests(unittest.IsolatedAsyncioTestCase):
    def service(self, *, modified=1):
        orders = SimpleNamespace(update_one=AsyncMock(return_value=SimpleNamespace(modified_count=modified)))
        return AutoRelease(orders), orders

    async def test_allocation_errors_release_using_original_guard_only(self):
        match = {"_id":"order-42", "state":"pending", "$expr":{"$gte":["$$NOW","$deadline"]},
                 "$and":[{"recommended_products":{"$exists":False}}]}
        for failure in (AutoSelectionError("invalid_history_phone"), AutoSelectionError("insufficient_gender_stock"),
                        AutoSelectionError("frozen_auto_selection_no_longer_eligible"),
                        RuntimeError("private error details must not appear")):
            with self.subTest(failure=type(failure).__name__):
                service, orders = self.service()
                service._allocate_and_release = AsyncMock(side_effect=failure)
                with self.assertLogs('app.services.auto_tester', level='WARNING') as logs:
                    result = await service.release(match, collation='simple')
                self.assertEqual(result.modified_count,1)
                orders.update_one.assert_awaited_once_with(match, {"$set":{"state":"not_seen"},
                    "$unset":{"tester_auto_retry_at":""}}, collation='simple')
                self.assertIn('order_id=order-42', '\n'.join(logs.output))
                self.assertIn('released_without_auto_selection', '\n'.join(logs.output))
                self.assertNotIn('private error details', '\n'.join(logs.output))

    async def test_snapshot_race_does_not_weaken_original_guard(self):
        service, orders = self.service(modified=0)
        service._allocate_and_release=AsyncMock(return_value=SimpleNamespace(modified_count=0))
        match={"_id":"order-42","state":"pending","$and":[{"recommended_products":{"$exists":False}}]}
        result=await service.release(match,collation='simple')
        self.assertEqual(result.modified_count,0)
        self.assertEqual(orders.update_one.call_args.args[0], match)

    async def test_successful_allocation_does_not_fallback(self):
        service, orders = self.service()
        service._allocate_and_release=AsyncMock(return_value=SimpleNamespace(modified_count=1))
        await service.release({"_id":"order-42"}, collation='simple')
        orders.update_one.assert_not_awaited()

    async def test_fallback_write_failure_propagates(self):
        service, orders = self.service()
        service._allocate_and_release=AsyncMock(side_effect=AutoSelectionError('auto_catalog_invalid'))
        orders.update_one.side_effect=RuntimeError('database unavailable')
        with self.assertLogs('app.services.auto_tester', level='WARNING') as logs:
            with self.assertRaisesRegex(RuntimeError,'database unavailable'):
                await service.release({"_id":"order-42"}, collation='simple')
        self.assertIn('fallback_write_failed', '\n'.join(logs.output))

    def test_invalid_switch_does_not_disable_expiry(self):
        from app.services.auto_tester import enabled
        with patch.dict('os.environ',{'TESTER_AUTO_SELECTION_ENABLED':'typo'}):
            with self.assertLogs('app.services.auto_tester',level='ERROR'):
                self.assertFalse(enabled())


if __name__=='__main__':unittest.main()
