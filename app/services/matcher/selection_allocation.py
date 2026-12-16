"""Complete the already-matched pack; never choose a new match based on history."""
from collections import Counter
import asyncio
import logging

from pymongo.errors import PyMongoError

from . import pack_allocation
from .selection_history import commercial_metadata, expand_identities
from .history import clean_pid

logger = logging.getLogger(__name__)


def identities(packs, metadata):
    aliases = {clean_pid(a): clean_pid(b) for a, b in metadata.get("aliases", {}).items()
               if clean_pid(a) and clean_pid(b)}
    genders = {}
    for pack in packs:
        for slot in pack["slots"]:
            pid, canonical = slot["pid"], slot["canonical_pid"]
            if pid != canonical:
                aliases[pid] = canonical
            genders.setdefault(pid, set()).add(pack["gender"])
            genders.setdefault(canonical, set()).add(pack["gender"])

    def canonical(pid):
        seen = set()
        while pid in aliases and pid not in seen:
            seen.add(pid)
            pid = aliases[pid]
        return pid

    return canonical, genders


def matcher_aliases(packs, slots):
    pids = {slot["pid"] for slot in slots}
    return sorted(expand_identities(pids, set(), (), packs,
                                    commercial_metadata().get("aliases", {}))[0] - pids)


def finish_slots(pack, packs, allowed, capacity, slots, available, *, metadata=None):
    """Fill shortfalls using live, distinct catalog PIDs. Rank conversion first.

    Prefer conversion-ranked products; within that group, the matched gender
    (including unisex) comes first. Other genders must be questionnaire-permitted.
    Unranked eligible stock
    is the fallback if the conversion list is exhausted or unavailable.
    """
    metadata = commercial_metadata() if metadata is None else metadata
    canonical, genders = identities(packs, metadata)
    used = {canonical(slot["canonical_pid"]) for slot in slots}
    used.update(canonical(slot["pid"]) for slot in slots)
    selected = list(slots)
    missing = Counter(dict(zip(pack_allocation.BANDS, pack_allocation.QUOTAS[capacity])))
    missing.subtract(slot["requested_band"] for slot in slots)
    def gender_priority(pid, identity):
        gender = metadata.get("gender", {}).get(identity)
        known = genders.get(pid, set()) | genders.get(identity, set())
        if isinstance(gender, str) and gender in {"men", "women", "unisex"}:
            known = {gender}
        if pack["gender"] in known or "unisex" in known:
            return 0
        return 1 if known.intersection(allowed) else None

    candidates = []
    for pid in available:
        identity = canonical(pid)
        priority = gender_priority(pid, identity)
        if identity in used or priority is None:
            continue
        commercial = metadata.get("commercial", {}).get(identity, {})
        conversion = commercial.get("conversion", {}) if isinstance(commercial, dict) else {}
        rank = conversion.get("rank") if isinstance(conversion, dict) else None
        ranked = type(rank) is int and rank > 0
        candidates.append((not ranked, priority, rank if ranked else 0, pid != identity, pid, identity))
    candidates.sort()
    for band in pack_allocation.BANDS:
        for _ in range(missing[band]):
            while candidates:
                unranked, _, _, _, pid, identity = candidates.pop(0)
                if identity not in used:
                    break
            else:
                raise pack_allocation.AllocationUnavailable("Insufficient eligible stock for matched pack")
            used.add(identity)
            source = "catalog" if unranked else "conversion"
            selected.append({"pid": pid, "canonical_pid": identity,
                             "slot_id": f"{source}:{pid}", "band": source,
                             "requested_band": band, "source": source})
    return selected


async def allocate_matched(db, eligible_products, pack, packs, allowed, capacity,
                           scores, rows, excluded, *, previous=()):
    stock = pack_allocation.available_pack_pids(rows) - excluded
    slots = pack_allocation.allocate_pack(pack, capacity, scores, stock,
                                         previous=previous, allow_partial=True)
    if len(slots) == capacity:
        return slots
    # The matched pack is exhausted. The wider catalog read is supplementary:
    # if it fails, reuse already-validated stock from all allowed packs.
    try:
        wide = await asyncio.wait_for(eligible_products(db), timeout=1.5)
        stock = pack_allocation.available_pack_pids(wide) - excluded
        # Fresh stock may have changed; recheck every retained choice.
        slots = pack_allocation.allocate_pack(pack, capacity, scores, stock,
                                             previous=slots, allow_partial=True)
    except (PyMongoError, TimeoutError) as error:
        logger.warning("Selection wider stock unavailable error_type=%s", type(error).__name__)
    return finish_slots(pack, packs, allowed, capacity, slots, stock)
