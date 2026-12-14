"""Independent expiry allocation. No customer receipt is fabricated.

All IO is scoped to an expiry worker run; the optimizer is pure and deterministic
for a given order, catalog, and history. No extra runtime dependencies.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import random
import re
import struct
import unicodedata
import zlib
from uuid import uuid4

DATA = Path(__file__).resolve().parents[2] / "data" / "auto_tester"
VERSION = "hybrid-v1"
ALGORITHM = "auto-allocation-v2"
logger = logging.getLogger(__name__)
MEN, WOMEN = "men", "women"
AUTO_GENDER_LABELS = {MEN: "تستر اتوماتیک مردانه", WOMEN: "تستر اتوماتیک زنانه",
                      "mix": "تستر اتوماتیک میکس"}
CONVERSION, REPEAT = "conversion", "repeat"
MARKER = "tester_selection_submission_id"
WRITTEN_AT = "tester_selection_written_at"
AUTO_FIELD = "tester_auto_selection"
AUTO_TIME = "tester_auto_selected_at"
SELECTIONS = "tester_selections"
TARGETS = {MEN: {MEN: 10, WOMEN: 0}, WOMEN: {MEN: 0, WOMEN: 10},
           "mix": {MEN: 4, WOMEN: 6}}
CANCELLED = {"cancelled", "canceled", "cancel", "refunded", "failed", "unpaid",
             "pending_payment", "awaiting_payment", "payment_pending", "لغو شده", "لغوشده", "مرجوع شده", "در انتظار پرداخت"}


class AutoSelectionError(ValueError):
    """Allocation cannot proceed; the expiry worker still releases the order."""


def enabled():
    raw = os.getenv("TESTER_AUTO_SELECTION_ENABLED", "false").strip().lower()
    if raw not in {"true", "false"}:
        logger.error("auto_tester event=disabled reason=invalid_auto_selection_switch")
        return False
    if raw == "false":
        logger.info("auto_tester event=disabled reason=feature_flag_false")
    return raw == "true"


def normalized_name(value):
    if not isinstance(value, str):
        return ""
    value = unicodedata.normalize("NFKC", value).casefold().translate(str.maketrans("يكى", "یکی"))
    value = value.replace("\u200c", " ").replace("\u200f", "").replace("\u200e", "")
    value = value.replace("\u200d", " ").replace("\ufeff", "")
    return re.sub(r"\s*\|\s*", " | ", " ".join(value.split()))


def request_gender(value):
    if value is None or value is False:
        return None
    if not isinstance(value, str):
        raise AutoSelectionError("unknown_tester_gender")
    key = normalized_name(value)
    if key in {"", "none", "no tester", "no_tester", "بدون تستر", "ندارد", "نمی خواهم", "تستر نمی خواهم"}:
        return None
    key = re.sub(r"^تستر\s+(?:عطرهای\s+)?", "", key)
    if re.fullmatch(r"میکس\s*\(\s*هم زنانه هم مردانه\s*\)", key):
        key = "میکس"
    aliases = {MEN: {"male", "man", "men", "m", "مردانه", "مردونه", "مرد"},
               WOMEN: {"female", "woman", "women", "f", "زنانه", "زنونه", "زن"},
               "mix": {"mix", "mixed", "both", "unisex", "میکس", "ترکیبی", "مختلط", "زنانه و مردانه", "مردانه و زنانه"}}
    for group, values in aliases.items():
        if key in values:
            return group
    raise AutoSelectionError("unknown_tester_gender")


def pid_string(value):
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return value.strip() if isinstance(value, str) and value.strip() else None


@dataclass(frozen=True)
class Catalog:
    pids: tuple
    index: dict
    gender: dict
    aliases: dict
    commercial: dict
    distances: tuple
    version: str

    def canonical(self, value):
        pid = pid_string(value)
        return self.aliases.get(pid, pid)

    def distance(self, a, b):
        return self.distances[self.index[a] * len(self.pids) + self.index[b]]

    def score(self, pid):
        return max((row["score"] for row in self.commercial.get(pid, {}).values()), default=0.0)


@lru_cache(maxsize=1)
def load_catalog():
    try:
        meta = json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))
        pids = tuple(meta["pids"])
        n = len(pids)
        raw = zlib.decompress((DATA / "distance.f32.zlib").read_bytes())
        if (n != 475 or len(set(pids)) != n or len(raw) != n*n*4
                or hashlib.sha256(raw).hexdigest() != meta["matrix_sha256"]):
            raise ValueError("bad matrix")
        d = struct.unpack(f"<{n*n}f", raw)
        if (set(meta["gender"]) != set(pids) or not set(meta["commercial"]) <= set(pids)
                or not set(meta["aliases"].values()) <= set(pids)
                or any(not math.isfinite(x) or not 0 <= x <= 1 for x in d)
                or any(abs(d[i*n+i]) > 1e-6 for i in range(n))
                or any(abs(d[i*n+j]-d[j*n+i]) > 1e-6 for i in range(n) for j in range(i))):
            raise ValueError("bad catalog")
        return Catalog(pids, {p:i for i,p in enumerate(pids)}, meta["gender"], meta["aliases"],
                       meta["commercial"], d, meta["version"])
    except (OSError, ValueError, KeyError, TypeError, struct.error, zlib.error) as error:
        raise AutoSelectionError("auto_catalog_invalid") from error


def roles(catalog, p):
    rec = catalog.commercial.get(p, {})
    return (CONVERSION in rec, REPEAT in rec)


def counts(catalog, pool):
    return Counter((catalog.gender[p], *roles(catalog, p)) for p in pool)


def feasible(c, slots, conv, repeat):
    """Exact feasibility for disjoint commercial roles and gender quotas."""
    def group(g, a, b):
        only_c, only_r, both, neither = (c[g, True, False], c[g, False, True],
                                         c[g, True, True], c[g, False, False])
        return (a+b <= slots[g] <= only_c+only_r+both+neither
                and a <= only_c+both and b <= only_r+both and a+b <= only_c+only_r+both)
    return any(group(MEN, a, b) and group(WOMEN, conv-a, repeat-b)
               for a in range(conv+1) for b in range(repeat+1))


def quality(catalog, chosen):
    pairs = [catalog.distance(a,b) for i,a in enumerate(chosen) for b in chosen[:i]]
    if not pairs:
        return catalog.score(chosen[0]) if chosen else 0.0
    return .45*min(pairs) + .40*(sum(pairs)/len(pairs)) + .15*sum(map(catalog.score,chosen))/len(chosen)


def pick(catalog, candidates, gender, *, seed):
    """Hybrid max-min + average pairwise diversity + business quality.

    Exact quota feasibility at each greedy step. Six deterministic starts and
    two local swap passes. Commercial targets 3+3 distinct; degrade only to
    the largest feasible total, preferring balanced roles and both categories.
    """
    slots = TARGETS[gender].copy()
    pool = sorted({p for p in candidates if p in catalog.index and slots.get(catalog.gender[p],0)})
    available = counts(catalog,pool)
    if not feasible(available,slots,0,0):
        raise AutoSelectionError("insufficient_gender_stock")
    targets = sorted(((c,r) for c in range(4) for r in range(4)),
                     key=lambda x:(int(bool(x[0] and x[1])),sum(x),-abs(x[0]-x[1]),x[0]),reverse=True)
    conv,repeat = next((c,r) for c,r in targets if feasible(available,slots,c,r))
    rng = random.Random(str(seed))
    best = None
    for run in range(6):
        left, remain = slots.copy(), available.copy()
        selected = []
        c,r = conv,repeat
        sequence = [role for i in range(max(c,r)) for role,n in ((CONVERSION,c),(REPEAT,r)) if i<n]
        if run % 2:
            sequence.reverse()
        sequence += [None]*(10-len(sequence))
        order_pool = pool.copy()
        for step,role in enumerate(sequence):
            def value(p):
                ds = [catalog.distance(p,q) for q in selected]
                business = catalog.commercial.get(p,{}).get(role,{}).get("score",catalog.score(p))
                return .45*min(ds,default=0)+.40*(sum(ds)/len(ds) if ds else 0)+.15*business
            choices = [p for p in order_pool if left[catalog.gender[p]]
                       and (role is None or role in catalog.commercial.get(p,{}))]
            # Jitter only the first seed, never the final objective or constraints.
            jitter = {p:rng.random()*.15 for p in choices} if step==0 and run else {}
            choices.sort(key=lambda p:(-value(p)-jitter.get(p,0),p))
            for p in choices:
                g=catalog.gender[p]; key=(g,*roles(catalog,p))
                left[g]-=1; remain[key]-=1
                nc=c-int(role==CONVERSION); nr=r-int(role==REPEAT)
                if feasible(remain,left,nc,nr):
                    selected.append(p);order_pool.remove(p);c,r=nc,nr;break
                left[g]+=1;remain[key]+=1
            else:
                raise AutoSelectionError("allocation_inconsistent")
        score = quality(catalog,selected)
        if best is None or score > best[0]:
            best=(score,selected)
    score, selected = best
    # Verify disjoint C/R assignment after every swap without assigning a PID twice.
    def commercial_ok(values):
        cs={p for p in values if CONVERSION in catalog.commercial.get(p,{})}
        rs={p for p in values if REPEAT in catalog.commercial.get(p,{})}
        return len(cs)>=conv and len(rs)>=repeat and len(cs|rs)>=conv+repeat
    for _ in range(2):
        improved = False
        for i, old in enumerate(selected):
            new, new_score = old, score
            for p in pool:
                if p in selected or catalog.gender[p]!=catalog.gender[old]:
                    continue
                trial=selected.copy();trial[i]=p
                if not commercial_ok(trial):
                    continue
                q=quality(catalog,trial)
                if q>new_score+1e-9:
                    new,new_score=p,q
            if new!=old:
                selected[i]=new;score=new_score;improved=True
        if not improved:
            break
    if (len(set(selected))!=10 or Counter(catalog.gender[p] for p in selected)!=Counter({g:n for g,n in slots.items() if n})
            or not commercial_ok(selected)):
        raise AutoSelectionError("allocation_inconsistent")
    return selected, {"conversion_quota":conv,"repeat_quota":repeat,"hybrid_score":round(score,6)}


class HistoryMap:
    """All product names, including unavailable and legacy rows, not stock filtered."""
    def __init__(self,catalog,rows):
        self.catalog=catalog
        self.names=defaultdict(set)
        self.by_pid=defaultdict(set)
        for row in rows:
            p=pid_string(row.get("pid"))
            if p is None:
                continue
            for key in ("name","label"):
                name=normalized_name(row.get(key))
                if name:
                    self.names[name].add(p);self.by_pid[p].add(name)

    def named_pids(self, name):
        return {self.catalog.canonical(p) for p in self.names.get(name, ())}

    def purchase(self,value):
        p=pid_string(value)
        if p is None:
            return set()
        result={self.catalog.canonical(p)}
        # Ambiguous exact names conservatively exclude every matching identity.
        for name in self.by_pid.get(p, ()):
            matches = self.named_pids(name)
            if self.catalog.canonical(p) in self.catalog.index:
                matches.intersection_update(self.catalog.index)
            result.update(matches)
        return result

    def tester(self,value):
        name=normalized_name(value)
        if not name or name not in self.names:
            raise AutoSelectionError("unmapped_tester_history")
        result=set()
        for p in self.names[name]:
            result.update(self.purchase(p))
        return result


def cancelled(row):
    for field in ("state", "status"):
        state = normalized_name(row.get(field))
        if state in CANCELLED or re.search(r"cancelled|canceled|unpaid", state):
            return True
    return False


def exclusions(mapping, current, history, *, issues=None, reasons=None):
    if issues is None:
        issues = Counter()
    result=set()
    if reasons is None:
        reasons = {}
    # Test diagnostics point to the exact source document/array offset, not raw names
    # or phone numbers. Bound detailed logs; aggregate counts remain complete.
    traced = 0

    def trace(row, field, index, reason):
        nonlocal traced
        if traced < 25 and logger.isEnabledFor(logging.INFO):
            logger.info("auto_tester event=history_item_ignored order_id=%s history_order_id=%s field=%s index=%s reason=%s",
                        current.get("_id"), row.get("_id"), field, index, reason)
            traced += 1

    # Conservative history: old imported orders can lack date_paid; exclude all
    # non-cancelled allocations and purchases rather than re-send an old scent.
    for row in [current,*history]:
        if row is not current and cancelled(row):
            continue
        products=row.get("product_id",[])
        if not isinstance(products,list):
            issues["invalid_purchase_history"] += 1
            trace(row, "product_id", None, "invalid_purchase_history")
            # Recover a scalar PID if possible, otherwise ignore the malformed field.
            products = [products] if pid_string(products) is not None else []
        for index, p in enumerate(products):
            mapped = mapping.purchase(p)
            if not mapped:
                issues["invalid_purchase_pid"] += 1
                trace(row, "product_id", index, "invalid_purchase_pid")
            elif not any(pid in mapping.catalog.index for pid in mapped):
                # Non-perfume items can legitimately be outside the research set.
                trace(row, "product_id", index, "purchase_pid_outside_matrix")
            result.update(mapped)
            for pid in mapped:
                reasons[pid] = "previous_purchase"
        # Recover known identities from historical names even for a missing PID.
        names = row.get("product_name")
        for name in names if isinstance(names, list) else (names,):
            for pid in mapping.named_pids(normalized_name(name)):
                reasons[pid] = "previous_purchase"
                result.add(pid)
        if row is current:
            continue
        testers=row.get("recommended_products")
        if testers is None: continue
        if not isinstance(testers,list):
            issues["invalid_tester_history"] += 1
            trace(row, "recommended_products", None, "invalid_tester_history")
            testers = [testers] if isinstance(testers, str) else []
        for index, name in enumerate(testers):
            try:
                mapped = mapping.tester(name)
                if not any(pid in mapping.catalog.index for pid in mapped):
                    trace(row, "recommended_products", index, "tester_pid_outside_matrix")
                result.update(mapped)
                for pid in mapped:
                    reasons.setdefault(pid, "previous_tester")
            except AutoSelectionError:
                # Preserve all other known exclusions from this customer's history.
                issues["unmapped_tester_history"] += 1
                trace(row, "recommended_products", index, "unmapped_tester_history")
    return result


def frozen_names(catalog, stock, gender, requested_gender, audit):
    """Revalidate the immutable winner against the latest stock and exclusions."""
    if (not isinstance(audit, dict) or audit.get("algorithm") not in (VERSION, ALGORITHM)
            or audit.get("data_version") != catalog.version
            or audit.get("requested_gender") != requested_gender):
        raise AutoSelectionError("inconsistent_frozen_auto_selection")
    canonical, pids, names = (audit.get(k) for k in ("canonical_pids", "pids", "selected_names"))
    if any(not isinstance(v, list) or len(v) != 10 or any(not isinstance(x, str) or not x for x in v)
           for v in (canonical, pids, names)):
        raise AutoSelectionError("inconsistent_frozen_auto_selection")
    if (len(set(canonical)) != 10 or len(set(pids)) != 10 or len(set(map(normalized_name, names))) != 10
            or any(p not in catalog.index or catalog.canonical(pid) != p for p, pid in zip(canonical, pids))
            or Counter(catalog.gender[p] for p in canonical) != Counter({g:n for g,n in TARGETS[gender].items() if n})):
        raise AutoSelectionError("inconsistent_frozen_auto_selection")
    legacy = audit["algorithm"] == VERSION
    strategy = "hybrid_fallback" if legacy else audit.get("strategy")
    if not legacy:
        refs = audit.get("reference_perfumes")
        if (audit.get("segment") not in ("general", "preference")
                or strategy not in ("preference", "default_pack", "hybrid_fallback")
                or not isinstance(refs, list) or len(refs) > 2
                or bool(refs) != (audit["segment"] == "preference")
                or any(not isinstance(r, dict) or not pid_string(r.get("pid"))
                       or catalog.canonical(r["pid"]) in canonical for r in refs)
                or (strategy == "preference" and audit["segment"] != "preference")):
            raise AutoSelectionError("inconsistent_frozen_auto_selection")
        if strategy == "default_pack" and (
                not isinstance(audit.get("pack_version"), int) or isinstance(audit["pack_version"], bool)
                or audit["pack_version"] < 1
                or not isinstance(audit.get("pack_id"), str) or not audit["pack_id"]
                or audit.get("pack_strategy") not in ("commercial", "olfactory")
                or not isinstance(audit.get("replacements"), list)):
            raise AutoSelectionError("inconsistent_frozen_auto_selection")
        if strategy == "preference":
            assignments = audit.get("reference_assignments")
            usable = {r["pid"] for r in refs if r["pid"] in catalog.index}
            if (not usable or not isinstance(assignments, list) or len(assignments) != 10
                    or any(not isinstance(a, dict) or a.get("pid") != p
                           or a.get("reference_pid") not in usable
                           or a.get("distance") != catalog.distance(a["reference_pid"], p)
                           for p, a in zip(canonical, assignments))
                    or Counter(a["reference_pid"] for a in assignments) != dict.fromkeys(usable, 10//len(usable))):
                raise AutoSelectionError("inconsistent_frozen_auto_selection")
    if strategy == "hybrid_fallback":
        c, r = audit.get("conversion_quota"), audit.get("repeat_quota")
        if (type(c) is not int or type(r) is not int or not 0 <= c <= 3 or not 0 <= r <= 3
                or not feasible(counts(catalog, canonical), TARGETS[gender], c, r)):
            raise AutoSelectionError("inconsistent_frozen_auto_selection")
    if any((pid, name) not in stock.get(p, ()) for p, pid, name in zip(canonical, pids, names)):
        raise AutoSelectionError("frozen_auto_selection_no_longer_eligible")
    return names.copy()


class AutoRelease:
    """Per-run cache of name mapping. Fresh eligible stock for each allocation."""
    def __init__(self,orders):
        self.orders=orders
        self.mapping=None
        self.selection_indexes_checked=False
        self.default_snapshot = None
        self.default_error = None

    async def get_mapping(self, *, order_id=None):
        if self.mapping is None:
            db=self.orders.database
            projection={"_id":0,"pid":1,"name":1,"label":1}
            rows=await db["products_api"].find({},projection).to_list()
            # Legacy names are supplementary; lack of access must not stop allocation.
            from pymongo.errors import PyMongoError
            try:
                rows += await db["products"].find({}, projection).to_list()
            except PyMongoError as error:
                logger.warning("auto_tester event=legacy_mapping_unavailable order_id=%s error_type=%s",
                               order_id, type(error).__name__)
            self.mapping=HistoryMap(load_catalog(),rows)
        return self.mapping

    async def default_packs(self):
        from .default_packs import effective
        if self.default_snapshot is None and self.default_error is None:
            try:
                self.default_snapshot = await effective(self.orders.database)
            except AutoSelectionError as exc:
                self.default_error = str(exc)
            except Exception:
                self.default_error = "default_pack_read_failed"
        if self.default_error:
            raise AutoSelectionError(self.default_error)
        return self.default_snapshot

    async def propose(self, current, catalog, stock, gender, excluded, total, references):
        from . import auto_preferences, default_packs
        order_id = current["_id"]
        segment = "preference" if references else "general"
        reasons = []
        unavailable = [r["pid"] for r in references if r["pid"] not in catalog.index]
        log = "auto_tester event=%s order_id=%s "
        logger.info(log + "segment=%s purchase_events=%d references=%d",
                    "customer_segment", order_id, segment, total, len(references))
        if unavailable:
            logger.info(log + "count=%d", "reference_outside_matrix", order_id, len(unavailable))

        def proposal(strategy, selected, details):
            physical = [min(stock[p], key=lambda item: (item[0] != p, item[0])) for p in selected]
            audit = {"algorithm": ALGORITHM, "data_version": catalog.version, "strategy": strategy,
                     "segment": segment, "requested_gender": current["tester_gender"],
                     "total_purchase_events": total, "reference_perfumes": references,
                     "unavailable_reference_pids": unavailable, "fallback_reasons": reasons.copy(),
                     "canonical_pids": selected, "pids": [x[0] for x in physical],
                     "selected_names": [x[1] for x in physical], **details}
            frozen_names(catalog, stock, gender, current["tester_gender"], audit)
            return audit

        def fallback(strategy, next_strategy, exc):
            reason = str(exc) if isinstance(exc, AutoSelectionError) else strategy + "_failed"
            reasons.append(reason)
            logger.warning(log + "strategy=%s next=%s reason=%s error_type=%s",
                           "allocation_fallback", order_id, strategy, next_strategy, reason, type(exc).__name__)

        if references:
            try:
                chosen, metrics = auto_preferences.nearest(catalog, stock, gender, references)
                audit = proposal("preference", chosen, metrics)
                logger.info(log + "usable_references=%d count=%d", "preference_allocated", order_id,
                            len(references) - len(unavailable), len(chosen))
                return audit
            except Exception as exc:
                fallback("preference", "default_pack", exc)
        try:
            snapshot = await self.default_packs()
            chosen, metrics = default_packs.allocate(snapshot, catalog, stock, gender, excluded, order_id)
            audit = proposal("default_pack", chosen, metrics)
            changes = metrics["replacements"]
            logger.info(log + "pack_id=%s version=%s preserved=%d replacements=%d",
                        "default_pack_selected", order_id, metrics["pack_id"], metrics["pack_version"],
                        10 - len(changes), len(changes))
            for change in changes:
                logger.info(log + "reason=%s method=%s", "default_pack_replacement", order_id,
                            change["reason"], change["method"])
            return audit
        except Exception as exc:
            fallback("default_pack", "hybrid_fallback", exc)
        try:
            return proposal("hybrid_fallback", *pick(catalog, stock, gender, seed=order_id))
        except Exception as exc:
            fallback("hybrid_fallback", "state_only", exc)
            raise

    async def record_failure(self, order_id, reason, collation):
        """Post-release only. Never create a selection or change a prepared winner."""
        from pymongo import timeout
        try:
            with timeout(0.25):
                await self.orders.database[SELECTIONS].update_one(
                    {"order_id": order_id, AUTO_FIELD: {"$exists": False},
                     "tester_auto_failure": {"$exists": False}, "status": {"$nin": ["submitted", "submitting"]}},
                    {"$set": {"tester_auto_failure": {"algorithm": ALGORITHM, "reason": reason}}},
                    collation=collation)
        except Exception as exc:
            logger.warning("auto_tester event=failure_audit_unavailable order_id=%s error_type=%s",
                           order_id, type(exc).__name__)

    async def selection_collection(self):
        from pymongo import ReadPreference
        from pymongo.write_concern import WriteConcern
        selections=self.orders.database[SELECTIONS].with_options(
            read_preference=ReadPreference.PRIMARY, write_concern=WriteConcern(w="majority"))
        if not self.selection_indexes_checked:
            indexes=await selections.index_information()
            for field in ("order_id", "token_hash"):
                if not any(list(index["key"]) == [(field,1)] and index.get("unique")
                           and not index.get("sparse") and index.get("partialFilterExpression") is None
                           and index.get("collation",{}).get("locale","simple") == "simple"
                           for index in indexes.values()):
                    raise AutoSelectionError("missing_auto_selection_indexes")
            self.selection_indexes_checked=True
        return selections

    async def freeze(self, selections, order_id, audit, *, collation):
        """Persist the winner BEFORE releasing. A concurrent worker must reuse it.

        The order's auto timestamp is the commit evidence. No second write is
        required after release, and no transaction/replica-set is required.
        Existing customer flow/receipt fields are never changed.
        """
        from pymongo.errors import DuplicateKeyError
        try:
            await selections.update_one({"order_id":order_id, AUTO_FIELD:{"$exists":False}}, {
                "$set":{AUTO_FIELD:audit},
                "$setOnInsert":{"order_id":order_id, "created_at":datetime.now(timezone.utc),
                                "status":"auto_only", "required_count":10,
                                # Unique non-token sentinel for the existing non-sparse token index.
                                "token_hash":"auto-only:"+uuid4().hex},
            }, upsert=True, collation=collation)
        except DuplicateKeyError:
            # Another writer (SMS creation or auto allocation) owns this order.
            pass
        saved=await selections.find_one({"order_id":order_id}, {AUTO_FIELD:1}, collation=collation)
        if saved is not None and AUTO_FIELD not in saved:
            # SMS creation won the upsert race; attach to its real selection.
            await selections.update_one({"order_id":order_id, AUTO_FIELD:{"$exists":False}},
                                        {"$set":{AUTO_FIELD:audit}}, collation=collation)
            saved=await selections.find_one({"order_id":order_id}, {AUTO_FIELD:1}, collation=collation)
        if not saved or not isinstance(saved.get(AUTO_FIELD),dict):
            raise AutoSelectionError("auto_selection_persistence_failed")
        return saved[AUTO_FIELD]

    async def release(self, match, *, collation):
        """Best effort allocation; the original expiry guard is always authoritative.

        Even an unexpected allocator/database-read error cannot prevent attempting
        the original state-only release. Never relax the state/deadline/receipt
        predicate. A failed fallback write is a real database failure and propagates.
        """
        order_id = match.get("_id")
        try:
            result = await self._allocate_and_release(match, collation=collation)
            if result.modified_count:
                return result
            reason = "allocation_snapshot_changed"
        except Exception as error:
            # This boundary deliberately isolates allocation from fulfilment.
            # Do not log raw database exceptions, product names or phone numbers.
            reason = str(error) if isinstance(error, AutoSelectionError) else "allocation_exception"
            logger.warning("auto_tester event=allocation_failed order_id=%s reason=%s error_type=%s",
                           order_id, reason, type(error).__name__)
        try:
            result = await self.orders.update_one(match, {
                "$set": {"state": "not_seen"}, "$unset": {"tester_auto_retry_at": ""},
            }, collation=collation)
        except Exception as error:
            logger.error("auto_tester event=fallback_write_failed order_id=%s reason=%s error_type=%s",
                         order_id, reason, type(error).__name__)
            raise
        if result.modified_count:
            logger.warning("auto_tester event=released_without_auto_selection order_id=%s reason=%s",
                           order_id, reason)
            if reason != "allocation_snapshot_changed":
                await self.record_failure(order_id, reason, collation)
        else:
            logger.info("auto_tester event=fallback_guard_not_matched order_id=%s reason=%s",
                        order_id, reason)
        return result

    async def _allocate_and_release(self,match,*,collation):
        from app.catalog import eligible_products
        from app.services.sms.faraz import normalize_recipient, SmsValidationError
        from pymongo import ReadPreference
        orders=self.orders.with_options(read_preference=ReadPreference.PRIMARY)
        fields=("phone","product_id","product_name","product_quantity","id","date_paid","status",
                "tester_gender","recommended_products",MARKER,WRITTEN_AT,AUTO_TIME)
        current=await orders.find_one(match,projection={key:1 for key in fields},collation=collation)
        if current is None:
            # Preserve the expected UpdateResult interface without a write.
            from pymongo.results import UpdateResult
            return UpdateResult({"n":0,"nModified":0},True)
        # Preserve every existing nonempty choice (customer or production), and
        # never manufacture a customer submission receipt. An empty/null placeholder
        # without receipt evidence can be replaced by a valid complete auto pack.
        existing=current.get("recommended_products")
        update={"state":"not_seen"}
        auto_allocated=False
        skip_reason = "existing_recommendations"
        if "recommended_products" in current and existing is not None and existing != []:
            if not isinstance(existing,list) or any(not isinstance(n,str) or not n.strip() for n in existing):
                raise AutoSelectionError("invalid_existing_recommendations")
        else:
            if MARKER in current or WRITTEN_AT in current or AUTO_TIME in current:
                raise AutoSelectionError("inconsistent_order_evidence")
            gender=request_gender(current.get("tester_gender"))
            skip_reason = "no_tester_requested"
            if gender is not None:
                try: phone=normalize_recipient(current.get("phone"))
                except SmsValidationError as error: raise AutoSelectionError("invalid_history_phone") from error
                mapping=await self.get_mapping(order_id=current["_id"]);catalog=mapping.catalog
                variants=[phone,phone[1:],"98"+phone[1:],"+98"+phone[1:],"0098"+phone[1:]]
                # Include exact original, ASCII and Persian/Arabic digit forms.
                variants=list(dict.fromkeys([current["phone"],*variants,*[v.translate(str.maketrans("0123456789",digits)) for v in variants for digits in ("۰۱۲۳۴۵۶۷۸۹","٠١٢٣٤٥٦٧٨٩")]]))
                cursor=orders.find({"phone":{"$in":variants},"_id":{"$ne":current["_id"]}},
                    {"id":1,"product_id":1,"product_name":1,"product_quantity":1,
                     "recommended_products":1,"date_paid":1,"state":1,"status":1})
                history=await cursor.to_list()
                issues = Counter()
                reasons = {}
                excluded=exclusions(mapping,current,history,issues=issues,reasons=reasons)
                from .auto_preferences import favorites
                total, references = favorites(mapping, current, history, issues)
                if issues:
                    logger.warning("auto_tester event=history_items_ignored order_id=%s counts=%s",
                                   current["_id"], dict(issues))
                # Include physical aliases in stock lookup but select canonical scents only.
                rows=await eligible_products(orders.database,pids=[*catalog.pids,*catalog.aliases])
                by_pid=defaultdict(list)
                stock_issues = Counter()
                for row in rows:
                    p=pid_string(row.get("pid"));name=row.get("name")
                    if p and isinstance(name,str) and name.strip():
                        by_pid[p].append(name)
                    else:
                        stock_issues["invalid_stock_row"] += 1
                stock=defaultdict(list)
                for p,names in by_pid.items():
                    canonical=catalog.canonical(p)
                    if len(names) != 1:
                        stock_issues["duplicate_stock_pid"] += 1
                        continue
                    if canonical in catalog.index and canonical not in excluded:
                        # Exact source name must resolve unambiguously to this scent.
                        try:
                            mapped = mapping.tester(names[0]).intersection(catalog.index)
                        except AutoSelectionError:
                            stock_issues["unmapped_stock_name"] += 1
                            continue
                        if mapped == {canonical}:
                            stock[canonical].append((p,names[0]))
                        else:
                            stock_issues["ambiguous_stock_name"] += 1
                if stock_issues:
                    logger.warning("auto_tester event=stock_items_ignored order_id=%s counts=%s",
                                   current["_id"], dict(stock_issues))
                if logger.isEnabledFor(logging.INFO):
                    pool_counts = Counter(catalog.gender[p] for p in stock)
                    logger.info("auto_tester event=candidate_pool order_id=%s gender=%s history_orders=%d excluded_matrix=%d eligible_rows=%d men=%d women=%d other=%d",
                                current["_id"], gender, len(history), len(excluded.intersection(catalog.index)),
                                len(rows), pool_counts[MEN], pool_counts[WOMEN],
                                len(stock)-pool_counts[MEN]-pool_counts[WOMEN])
                selections=await self.selection_collection()
                saved=await selections.find_one({"order_id":current["_id"]}, {AUTO_FIELD:1}, collation=collation)
                if saved is not None and AUTO_FIELD in saved:
                    frozen=saved[AUTO_FIELD]
                else:
                    proposed = await self.propose(current, catalog, stock, gender, reasons, total, references)
                    frozen=await self.freeze(selections,current["_id"],proposed,collation=collation)
                names=frozen_names(catalog,stock,gender,current["tester_gender"],frozen)
                update.update(recommended_products=names,tester_gender=AUTO_GENDER_LABELS[gender])
                auto_allocated=True
        # Compare all source fields (including existence and BSON type), in the same
        # write as state+recommendations. Original worker deadline guard remains intact.
        guards=[]
        for key in fields:
            guards.append({key:{"$exists":key in current}})
            if key in current:
                guards.append({"$expr":{"$and":[{"$eq":[f"${key}",{"$literal":current[key]}]},
                    {"$eq":[{"$type":f"${key}"},{"$type":{"$literal":current[key]}}]}]}})
        write={"$set":update,"$unset":{"tester_auto_retry_at":""}}
        if auto_allocated:
            write["$currentDate"]={AUTO_TIME:True}
        result = await orders.update_one({"$and":[match,*guards]}, write,collation=collation)
        if auto_allocated and result.modified_count:
            c, r = frozen.get("conversion_quota"), frozen.get("repeat_quota")
            strategy = VERSION if frozen["algorithm"] == VERSION else frozen["strategy"]
            logger.info("auto_tester event=allocated order_id=%s gender=%s strategy=%s conversion=%s repeat=%s count=%d",
                        current["_id"], gender, strategy, c, r, len(names))
            if strategy in (VERSION, "hybrid_fallback") and (c < 3 or r < 3):
                logger.warning("auto_tester event=commercial_quota_reduced order_id=%s conversion=%d repeat=%d",
                               current["_id"], c, r)
        elif result.modified_count:
            logger.info("auto_tester event=auto_skipped order_id=%s reason=%s", current["_id"], skip_reason)
        return result
