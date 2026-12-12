"""Questionnaire-to-pack matcher. Pure computation; independent of UI and Mongo."""
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
from random import SystemRandom
import json
import math

from app.services.questionnaire.bank import fingerprint

VERSION = "pack-matcher-v1.2"
TIE_TOLERANCE = 1e-9
DIRECT_NEGATIVE_PRIORITY = 2.0
PACK_PATH = Path(__file__).resolve().parents[3] / "data" / "tester_packs.json"
BANDS = {"core": 4, "near": 2, "medium": 2, "far": 2}
SILLAGE = ("intimate", "moderate", "strong", "enormous")
LONGEVITY = ("veryWeak", "weak", "moderate", "longLasting", "eternal")
SCALES = {"temperature": ("cool", "neutral", "warm"),
          "sweetness": ("low", "medium", "high"),
          "freshness": ("low", "medium", "high")}


class PackDataError(ValueError):
    pass


def validate_packs(data):
    packs = data["packs"]
    expected = {f"M{i:02}" for i in range(1, 12)} | {f"W{i:02}" for i in range(1, 18)}
    if data["schema_version"] != 1 or len(packs) != 28 or {p["pack_id"] for p in packs} != expected:
        raise PackDataError("Invalid pack inventory")
    for pack in packs:
        slots = pack["slots"]
        if (pack["gender"] != ("men" if pack["pack_id"].startswith("M") else "women")
                or Counter(s["band"] for s in slots) != BANDS
                or len({s["slot_id"] for s in slots}) != 10
                or len({s["canonical_pid"] for s in slots}) != 10
                or len({s["pid"] for s in slots}) != 10
                or any(not isinstance(s["pid"], str) or not s["pid"].isdigit() for s in slots)):
            raise PackDataError("Invalid slots: " + pack["pack_id"])
    return data


@lru_cache(maxsize=1)
def load_packs():
    return validate_packs(json.loads(PACK_PATH.read_text(encoding="utf-8")))


def number(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None


def rows(doc, field):
    value = doc.get(field)
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else None


def weighted_map(doc, field, key, weight, scale):
    values = rows(doc, field)
    if values is None:
        return None
    result = {}
    for row in values:
        k, v = row.get(key), number(row.get(weight))
        if isinstance(k, str) and k.strip() and v is not None and v > 0:
            k = k.strip().casefold()
            result[k] = max(result.get(k, 0), min(v / scale, 1))
    return result or None


def vote_distribution(doc, field, keys):
    data = doc.get(field)
    if not isinstance(data, dict):
        return None
    votes = data.get("votes", data)
    if not isinstance(votes, dict):
        return None
    counts = [max(0., number(votes.get(k)) or 0.) for k in keys]
    total = sum(counts)
    return [v / total for v in counts] if total else None


def features(doc):
    """Retain unknown fields as None. Note presence is not concentration."""
    note_ids = set()
    for field in ("notesTop", "notesMiddle", "notesBase", "notesUnsorted"):
        for note in rows(doc, field) or []:
            value = note.get("noteId")
            if isinstance(value, (int, str)) and not isinstance(value, bool) and str(value).isdigit():
                note_ids.add(int(value))
    olfactory = doc.get("olfactory_preferences")
    olfactory = olfactory if isinstance(olfactory, dict) else {}
    result = {
        "mainAccords": weighted_map(doc, "mainAccords", "name", "strength", 100),
        "descriptiveTags": weighted_map(doc, "descriptiveTags", "id", "weight", 3),
        "notes": note_ids or None,
        "sillage": vote_distribution(doc, "sillage", SILLAGE),
        "seasonVotes": vote_distribution(doc, "seasonVotes", ("day", "night")),
        "longevity": None,
    }
    longevity = vote_distribution(doc, "longevity", LONGEVITY)
    if longevity:
        result["longevity"] = sum(i * v for i, v in enumerate(longevity)) / 4
    else:
        data = doc.get("longevity")
        avg = number(data.get("average")) if isinstance(data, dict) else None
        if avg is not None and 1 <= avg <= 5:
            result["longevity"] = (avg - 1) / 4
    for k, scale in SCALES.items():
        value = olfactory.get(k)
        result["olfactory_preferences." + k] = scale.index(value) if value in scale else None
    return result


def signal_value(signal, item):
    """Satisfaction 0..1 or None (unknown). Negative signals use recorded presence."""
    field, mode, values = signal["field"], signal["mode"], signal["values"]
    data = item.get(field)
    if data is None:
        return None
    if mode == "any_max":
        value = max(data.get(v.casefold(), 0.) for v in values)
    elif mode == "any_present":
        value = float(any(v in data for v in values))
    elif mode == "target":
        if field == "sillage":
            index = SILLAGE.index(values[0])
            value = sum(p * (1 - abs(i-index)/3) for i,p in enumerate(data))
        else:
            scale = SCALES[field.split(".")[-1]]
            value = 1 - abs(data - scale.index(values[0])) / (len(scale)-1)
    elif mode == "avoid_high":
        value = sum(data[SILLAGE.index(v)] for v in values)
    elif mode == "day_night_share":
        value = data[("day", "night").index(values[0])]
    elif mode == "prefer_higher":
        value = data
    else:
        raise PackDataError("Unsupported signal mode")
    return 1 - value if signal["polarity"] == "negative" else value


def prepare_signals(profile, core_features):
    """Deduplicate exact signals, prioritize stronger contradictory targets.
    Each field/polarity has a bounded weight; alternatives use max, not sum.
    """
    unique = {}
    for signal in profile["positive_signals"] + profile["negative_signals"]:
        key = (signal["field"], signal["mode"], signal["polarity"], tuple(sorted(signal["values"])))
        if key not in unique or signal["weight"] > unique[key]["weight"]:
            unique[key] = signal
    # Only informative signals may suppress a weaker conflicting signal.
    # Keep raw evidence in the profile, including direct negative preferences.
    informative, ignored = [], []
    for s in unique.values():
        values = [v for item in core_features if (v := signal_value(s, item)) is not None]
        if not values or max(values)-min(values) < 1e-9:
            ignored.append({"question_id": s["question_id"], "reason": "non_discriminative_or_missing"})
        else:
            informative.append(s)
    active = []
    for s in informative:
        stronger = [t for t in informative if t["field"] == s["field"] and t["weight"] > s["weight"]]
        conflict = any(
            (s["mode"] == t["mode"] == "target" and s["values"] != t["values"])
            or (s["polarity"] != t["polarity"] and bool(set(s["values"]) & set(t["values"])))
            for t in stronger
        )
        if conflict:
            ignored.append({"question_id": s["question_id"], "reason": "conflict"})
        else:
            active.append(s)
    return active, ignored


def group_signals(signals):
    groups = defaultdict(list)
    for signal in signals:
        groups[(signal["field"], signal["polarity"])].append(signal)
    return groups


def perfume_score(item, groups):
    """Bound direct dislikes separately from ordinary weighted satisfaction.

    Unknown stays neutral. Direct note/accord dislikes use the largest weighted
    recorded presence as a risk, not another group in the ordinary average.
    """
    if not groups:
        return None
    total = weight = 0.
    direct_risks = []
    for (field, polarity), signals in groups.items():
        raw = [(signal_value(s, item), s["weight"]) for s in signals]
        if polarity == "negative" and field in {"notes", "mainAccords"}:
            direct_risks.extend((1 - (.5 if v is None else v))*w for v,w in raw)
            continue
        budget = max(s["weight"] for s in signals)
        satisfaction = sum((.5 if v is None else v)*w for v,w in raw) / sum(w for _,w in raw)
        total += budget * satisfaction
        weight += budget
    if not direct_risks:
        return total / weight
    avoidance = 1 - max(direct_risks)
    if not weight:
        return avoidance
    # Keep the 0..1 score range; a full-strength recorded dislike cannot
    # be outweighed by ordinary positive evidence on a single perfume.
    return (total / weight + DIRECT_NEGATIVE_PRIORITY * avoidance) / (1 + DIRECT_NEGATIVE_PRIORITY)


def pack_score(scores):
    ranked = sorted(scores, reverse=True)
    if len(ranked) != 4:
        raise PackDataError("Exactly four core scores required")
    return .6 * sum(ranked[:2])/2 + .4 * sum(ranked)/4


def same_pack_rank(first, second):
    score, longevity = first
    other_score, other_longevity = second
    return (abs((score or 0) - (other_score or 0)) < TIE_TOLERANCE
            and abs(longevity - other_longevity) < TIE_TOLERANCE)


def match(profile, pack_data, fragrance_features, *, rng=None, include_scores=False):
    rng = rng or SystemRandom()
    allowed = profile["filters"]["allowed_pack_genders"]
    packs = [p for p in pack_data["packs"] if p["gender"] in allowed]
    core_ids = {s["pid"] for p in packs for s in p["slots"] if s["band"] == "core"}
    if not packs or any(pid not in fragrance_features or not any(
            v is not None for v in fragrance_features[pid].values()) for pid in core_ids):
        raise PackDataError("Missing eligible core perfume data")
    active, ignored = prepare_signals(profile, [fragrance_features[pid] for pid in sorted(core_ids)])
    # Longevity was asked as a tie-breaker, not a target duration.
    primary = group_signals([s for s in active if s["field"] != "longevity"])
    secondary = group_signals([s for s in active if s["field"] == "longevity"])
    groups = primary or secondary
    scores = {pid: perfume_score(item, groups) for pid,item in fragrance_features.items()}
    ranked = []
    for p in packs:
        ids = [s["pid"] for s in p["slots"] if s["band"] == "core"]
        score = pack_score([scores[pid] for pid in ids]) if groups else None
        tie = pack_score([perfume_score(fragrance_features[pid], secondary) for pid in ids]) if primary and secondary else 0.
        ranked.append((p, score, tie))
    ranked.sort(key=lambda r: (-(r[1] or 0), -r[2], r[0]["pack_id"]))
    best = ranked[0]
    ties = [r for r in ranked if same_pack_rank(r[1:], best[1:])]
    selected, score, _ = rng.choice(ties)
    fallback = not groups

    def reported_score(pid):
        # Keep neutral imputation for ranking, but do not report it as a
        # measured match when none of the scoring fields are available.
        item = fragrance_features.get(pid, {})
        if not any(item.get(field) is not None for field, _ in groups):
            return None
        return scores.get(pid)

    # Distinct signal groups, not calibrated statistical confidence.
    return {"matcher_version": VERSION, "pack_version": pack_data["pack_version"],
            "pack_sha256": fingerprint(pack_data), "mapping_sha256": profile["mapping_sha256"],
            "pack_id": selected["pack_id"], "gender": selected["gender"],
            "olfactory_group_fa": selected["olfactory_group_fa"],
            "score": score, "fallback": fallback, "tie_count": len(ties),
            "informative_signal_count": len(active), "effective_group_count": len(groups),
            "evidence_weight": sum(max(s["weight"] for s in group) for group in groups.values()),
            "ignored_signals": ignored,
            **({"perfume_scores": scores} if include_scores else {}),
            "ranking": [{"pack_id": p["pack_id"], "score": v, "longevity_tiebreak": t} for p,v,t in ranked],
            "perfumes": [{**s, "score": reported_score(s["pid"])} for s in selected["slots"]]}
