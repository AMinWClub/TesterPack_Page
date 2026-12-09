"""Pure cache tests, independent of MongoDB and the API framework."""
import unittest
from unittest.mock import AsyncMock, patch

from app.services.questionnaire.bank import QuestionnaireError, Schedule, ScheduleCache, read_bank


class ScheduleCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_version_and_database_isolation(self):
        cache = ScheduleCache()
        a, b = object(), object()
        load = AsyncMock(side_effect=lambda version: Schedule(read_bank()))
        first = await cache.get(a, 1, load)
        self.assertIs(await cache.get(a, 1, load), first)
        self.assertIsNot(await cache.get(a, 2, load), first)
        self.assertIsNot(await cache.get(b, 1, load), first)
        self.assertEqual(load.await_count, 3)

    async def test_expired_or_failed_load_never_serves_stale_data(self):
        cache = ScheduleCache(ttl=5)
        db = object()
        schedule = Schedule(read_bank())
        load = AsyncMock(side_effect=[schedule, QuestionnaireError('missing bank'), schedule])
        with patch('app.services.questionnaire.bank.monotonic') as clock:
            clock.return_value = 0
            self.assertIs(await cache.get(db, 1, load), schedule)
            clock.return_value = 4
            self.assertIs(await cache.get(db, 1, load), schedule)
            clock.return_value = 5
            with self.assertRaises(QuestionnaireError):
                await cache.get(db, 1, load)
            self.assertIs(await cache.get(db, 1, load), schedule)
        self.assertEqual(load.await_count, 3)

    async def test_lru_is_bounded(self):
        cache = ScheduleCache(max_entries=2)
        db = object()
        load = AsyncMock(side_effect=lambda version: Schedule(read_bank()))
        await cache.get(db, 1, load)
        await cache.get(db, 2, load)
        await cache.get(db, 1, load)
        await cache.get(db, 3, load)
        self.assertEqual(len(cache.entries), 2)
        await cache.get(db, 1, load)
        self.assertEqual(load.await_count, 3)
        await cache.get(db, 2, load)
        self.assertEqual(load.await_count, 4)
        self.assertEqual(len(cache.entries), 2)
