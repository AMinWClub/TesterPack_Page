"""Targeted product read and canonical PID regression tests."""
import unittest
from unittest.mock import AsyncMock, Mock

from app import selections
from app.catalog import PRODUCT_FILTER, eligible_products


class ProductLookupTests(unittest.IsolatedAsyncioTestCase):
    def setup_db(self, rows):
        collection = Mock()
        collection.find.return_value.to_list = AsyncMock(return_value=rows)
        return {'products_api': collection}, collection

    async def test_query_uses_exact_catalog_filter_and_requested_pid_variants(self):
        db, coll = self.setup_db([{'pid': 12, 'name': ' Original '}, {'pid': '0012', 'name': 'Zero'}])
        self.assertEqual(await selections.product_names(db, ['0012', '12']), ['Zero', ' Original '])
        coll.find.assert_called_once_with({'$and': [PRODUCT_FILTER, {'pid': {'$in': ['0012', '12', 12]}}]},
                                          {'_id': 0, 'pid': 1, 'name': 1})
        coll.find.return_value.to_list.assert_awaited_once()

    async def test_empty_selection_needs_no_query(self):
        db, coll = self.setup_db([])
        self.assertEqual(await selections.product_names(db, []), [])
        self.assertEqual(await eligible_products(db, pids=[]), [])
        coll.find.assert_not_called()

    async def test_duplicate_or_missing_or_invalid_name_fails_closed(self):
        for rows, code in (([{'pid': 12, 'name': 'A'}, {'pid': '12', 'name': 'B'}], 'invalid_products'),
                           ([], 'products_unavailable'),
                           ([{'pid': 12, 'name': '  '}], 'invalid_products')):
            db, _ = self.setup_db(rows)
            with self.subTest(code=code), self.assertRaises(selections.HTTPException) as ctx:
                await selections.product_names(db, ['12'])
            self.assertEqual(ctx.exception.detail['code'], code)
