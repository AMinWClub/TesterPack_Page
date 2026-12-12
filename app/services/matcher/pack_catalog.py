"""Batched, bounded perfume feature cache shared by preview and live matching."""
import asyncio
from time import monotonic

from app.catalog import canonical_pid, pid_variants
from .pack_matching import features, load_packs, PackDataError

PROJECTION = {"_id": 0, **{k: 1 for k in (
    "pid", "mainAccords", "descriptiveTags", "notesTop", "notesMiddle",
    "notesBase", "notesUnsorted", "olfactory_preferences", "sillage",
    "longevity", "seasonVotes",
)}}


class PackCatalog:
    def __init__(self, db, ttl=60):
        self.db = db
        self.ttl = ttl
        self.lock = asyncio.Lock()
        self.snapshot = None
        self.expires = 0

    async def get(self):
        if self.snapshot is not None and monotonic() < self.expires:
            return self.snapshot
        async with self.lock:
            if self.snapshot is not None and monotonic() < self.expires:
                return self.snapshot
            data = load_packs()
            pids = {s["pid"] for p in data["packs"] for s in p["slots"]}
            variants = [v for pid in sorted(pids) for v in pid_variants(pid)]
            docs = await self.db["fragrantica_products"].find(
                {"pid": {"$in": variants}}, PROJECTION).to_list()
            result = {}
            # String PID wins over integer alias, as in existing catalog.
            seen = set()
            for doc in sorted(docs, key=lambda d: isinstance(d.get("pid"), str)):
                pid = canonical_pid(doc.get("pid"))
                if pid not in pids:
                    continue
                key = (pid, type(doc.get("pid")))
                if key in seen:
                    raise PackDataError("Duplicate Fragrantica PID: " + pid)
                seen.add(key)
                result[pid] = features(doc)
            self.snapshot = result
            self.expires = monotonic() + self.ttl
            return result
