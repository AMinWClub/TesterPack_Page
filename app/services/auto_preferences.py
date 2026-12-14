"""Lifetime purchase events and exact quota-constrained nearest-neighbour allocation."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import math
import re

from .auto_tester import AutoSelectionError, TARGETS, cancelled, normalized_name, pid_string


def paid_order(row, now):
    oid = row.get("id")
    if not isinstance(oid, str) or not oid.startswith(("OR", "IP")) or cancelled(row):
        return False
    paid = row.get("date_paid")
    try:
        if isinstance(paid, str):
            paid = datetime.fromisoformat(paid.strip().replace("Z", "+00:00"))
        if not isinstance(paid, datetime):
            return False
        return (paid if paid.tzinfo else paid.replace(tzinfo=timezone.utc)) <= now
    except (ValueError, OverflowError):
        return False


def nonpositive(value):
    try:
        number = float(value)
        return not isinstance(value, bool) and math.isfinite(number) and number <= 0
    except (ValueError, TypeError, OverflowError):
        return False


def favorites(mapping, current, history, issues, *, now=None):
    """Match the research's order, item and duplicate filters independently of exclusions."""
    now = now or datetime.now(timezone.utc)
    rows = [r for r in (current, *history) if paid_order(r, now)]
    occurrences = Counter(r["id"] for r in rows)
    # Merge names and known aliases transitively, even for out-of-matrix PIDs.
    orders = defaultdict(set)
    parent = {}
    catalog = mapping.catalog

    def root(pid):
        parent.setdefault(pid, pid)
        while parent[pid] != pid:
            parent[pid] = parent[parent[pid]]
            pid = parent[pid]
        return pid

    def priority(pid):
        return (pid not in catalog.index, pid)

    by_name = {}
    for row in rows:
        oid = row["id"]
        if occurrences[oid] > 1:
            issues["duplicate_order_id"] += 1
            continue
        ids, names = row.get("product_id"), row.get("product_name")
        if not isinstance(ids, list) or not isinstance(names, list) or len(names) != len(ids):
            issues["invalid_id_name_arrays"] += 1
            continue
        quantities = row.get("product_quantity")
        if not isinstance(quantities, list) or len(quantities) != len(ids):
            quantities = [None] * len(ids)
        for raw, label, qty in zip(ids, names, quantities):
            pid, name = pid_string(raw), normalized_name(label)
            if not name or not pid:
                issues["invalid_fragrance_item"] += 1
                continue
            if ("عطر" not in name or "شمع" in name or re.search(r"(?:پک|بسته).*تستر|تستر.*(?:پک|بسته)", name)
                    or nonpositive(qty)):
                continue
            p = catalog.canonical(pid)
            matches = mapping.purchase(pid) | mapping.named_pids(name)
            matches.add(by_name.setdefault(name, p))
            roots = {root(x) for x in matches}
            winner = min(roots, key=priority)
            for x in roots:
                parent[x] = winner
            orders[oid].add(p)
    counts = Counter(p for order in orders.values() for p in {root(x) for x in order})
    total = sum(counts.values())
    refs = [{"pid": p, "purchase_count": n, "purchase_share": n / total}
            for p, n in sorted(counts.items()) if n >= 2 and 2*n >= total]
    return total, refs


def nearest(catalog, stock, gender, references):
    """Minimize total distance, then maximize commercial score on exact ties.

    For each gender, DP keeps the cheapest disjoint assignment for every pair
    of reference counts. Combine the two tables at the required reference split.
    """
    refs = [r["pid"] for r in references if r["pid"] in catalog.index]
    if not refs:
        raise AutoSelectionError("reference_outside_matrix")
    if len(refs) == 1:
        ref = refs[0]
        chosen = []
        for group, quota in TARGETS[gender].items():
            pool = [p for p in stock if p != ref and catalog.gender[p] == group]
            if len(pool) < quota:
                raise AutoSelectionError("preference_insufficient_stock")
            pool.sort(key=lambda p: (catalog.distance(ref, p), -catalog.score(p), p))
            chosen.extend((ref, p, catalog.distance(ref, p)) for p in pool[:quota])
    else:
        chosen = paired_assignment(catalog, stock, gender, refs)
    return [p for _, p, _ in chosen], {
        "reference_assignments": [{"reference_pid": ref, "pid": p, "distance": d} for ref, p, d in chosen]
    }


def paired_assignment(catalog, stock, gender, refs):
    limit = 5
    tables = []
    for group, quota in TARGETS[gender].items():
        table = {(0, 0): (0.0, 0.0, ())}
        for p in sorted(stock):
            if not quota or p in refs or catalog.gender[p] != group:
                continue
            distances = [catalog.distance(ref, p) for ref in refs]
            commercial = catalog.score(p)
            # Snapshot before this PID, so it cannot be selected twice.
            for (a, b), (cost, score, chosen) in list(table.items()):
                if a + b == quota:
                    continue
                for j, ref in enumerate(refs):
                    key = (a + (j == 0), b + (j == 1))
                    if max(key) > limit:
                        continue
                    d = distances[j]
                    value = (cost + d, score - commercial, chosen + ((ref, p, d),))
                    if key not in table or value < table[key]:
                        table[key] = value
        tables.append([v for k, v in table.items() if sum(k) == quota])
    options = [(a + b, s + t, x + y) for a, s, x in tables[0] for b, t, y in tables[1]
               if sum(ref == refs[0] for ref, _, _ in x + y) == limit]
    if not options:
        raise AutoSelectionError("preference_insufficient_stock")
    return min(options)[2]
