"""Allocate eligible stock from fixed packs without changing their rankings."""
from collections import Counter
from random import SystemRandom

from app.catalog import canonical_pid
from .pack_matching import same_pack_rank

VERSION = "pack-allocation-v2"
MAX_CAPACITY = 10
BANDS = ("core", "near", "medium", "far")
QUOTAS = (
    (0, 0, 0, 0), (1, 0, 0, 0), (2, 0, 0, 0), (2, 1, 0, 0),
    (2, 1, 1, 0), (2, 1, 1, 1), (3, 1, 1, 1), (3, 2, 1, 1),
    (4, 2, 1, 1), (4, 2, 2, 1), (4, 2, 2, 2),
)


class AllocationUnavailable(ValueError):
    """No eligible pack can satisfy the full capacity."""


def pack_candidate_pids(packs):
    return sorted({slot["pid"] for pack in packs for slot in pack["slots"]})


def available_pack_pids(rows):
    counts = Counter(canonical_pid(row.get("pid")) for row in rows)
    return {pid for row in rows if (pid := canonical_pid(row.get("pid"))) is not None
            and counts[pid] == 1 and isinstance(row.get("name"), str) and row["name"].strip()}


def allocate_pack(pack, capacity, scores, available, *, rng=None, previous=(), allow_partial=False):
    if type(capacity) is not int or not 1 <= capacity <= MAX_CAPACITY:
        raise ValueError("Invalid matcher capacity")
    rng = rng or SystemRandom()
    pools = {band: [slot for slot in pack["slots"] if slot["band"] == band] for band in BANDS}
    for band, slots in pools.items():
        rng.shuffle(slots)
        if band == "core":
            slots.sort(key=lambda slot: (scores.get(slot["pid"]) is None, -(scores.get(slot["pid"]) or 0)))

    pids, canonical = set(), set()
    allocated = {band: [] for band in BANDS}

    def reserve(slot, requested, replaced=None):
        pid = slot["pid"]
        identity = canonical_pid(slot["canonical_pid"])
        if pid not in available or identity is None or pid in pids or identity in canonical:
            return False
        pids.add(pid)
        canonical.add(identity)
        allocated[requested].append({
            "pid": pid, "canonical_pid": identity, "slot_id": slot["slot_id"],
            "band": slot["band"], "requested_band": requested,
            **{key: slot[key] for key in ("replaced_slot_id", "replaced_pid", "source") if key in slot},
            **({"replaced_slot_id": replaced["slot_id"], "replaced_pid": replaced["pid"]} if replaced else {}),
        })
        return True

    def take(source, requested, replaced):
        while pools[source]:
            if reserve(pools[source].pop(0), requested, replaced):
                return True
        return False

    quotas = dict(zip(BANDS, QUOTAS[capacity]))
    missing = {}
    for band, quota in quotas.items():
        if previous:
            # Keep valid saved choices and fill only their missing slots.
            planned = [slot for slot in previous if slot["requested_band"] == band]
        else:
            planned, pools[band] = pools[band][:quota], pools[band][quota:]
        missing[band] = [slot for slot in planned if not reserve(slot, band)]
        missing[band].extend([None] * (quota - len(planned)))
    # Give every band first use of its own surplus before borrowing across bands.
    for band in BANDS:
        missing[band] = [slot for slot in missing[band] if not take(band, band, slot)]
    for index, band in enumerate(BANDS):
        nearest = sorted((i for i in range(len(BANDS)) if i != index), key=lambda other: (abs(index - other), other))
        for slot in missing[band]:
            if not any(take(BANDS[other], band, slot) for other in nearest) and not allow_partial:
                raise AllocationUnavailable("Insufficient eligible stock in pack")
    return [slot for band in BANDS for slot in allocated[band]]


def ranked_candidates(original, ranking, eligible_ids, fallback, rng):
    if original in eligible_ids:
        yield original

    if fallback:
        remaining = [pid for pid in eligible_ids if pid != original]
        rng.shuffle(remaining)
        yield from remaining
        return

    remaining = {pid: rank for pid, rank in ranking.items() if pid in eligible_ids}
    while remaining:
        # Anchor the tolerance to the highest-ranked member, even if it was the
        # original match. Pairwise chaining could merge distinct rank groups.
        first = next(iter(remaining))
        best = remaining.pop(first)
        tied = [pid for pid, rank in remaining.items() if same_pack_rank(rank, best)]
        for pid in tied:
            del remaining[pid]
        candidates = [pid for pid in (first, *tied) if pid != original]
        rng.shuffle(candidates)
        yield from candidates


def allocate_ranked(result, packs, capacity, available, allowed_genders, *, rng=None):
    rng = rng if rng is not None else SystemRandom()
    by_id = {pack["pack_id"]: pack for pack in packs if pack["gender"] in allowed_genders}
    ranking = {row["pack_id"]: (row["score"], row["longevity_tiebreak"]) for row in result["ranking"]}
    original = result["pack_id"]
    for pack_id in ranked_candidates(original, ranking, by_id, result["fallback"], rng):
        try:
            slots = allocate_pack(by_id[pack_id], capacity, result["perfume_scores"], available, rng=rng)
        except AllocationUnavailable:
            continue
        return pack_id, ranking.get(pack_id, (None, 0))[0], slots
    raise AllocationUnavailable("No ranked pack has enough eligible perfumes")


def related_pack_pids(packs, pids):
    canonical = pids | {canonical_pid(slot["canonical_pid"]) for pack in packs for slot in pack["slots"]
                        if slot["pid"] in pids}
    aliases = {slot["pid"] for pack in packs for slot in pack["slots"]
               if canonical_pid(slot["canonical_pid"]) in canonical}
    return canonical | aliases


def excluded_alias_pids(packs, slots):
    canonical = {slot["canonical_pid"] for slot in slots}
    return sorted(related_pack_pids(packs, canonical) - {slot["pid"] for slot in slots})
