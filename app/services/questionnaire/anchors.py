"""Version-2 allocation: deterministic balance by role; random preview only."""
from collections import Counter
from itertools import combinations
from random import choice, sample, shuffle

from .bank import GENDER_ID, SECTIONS, Schedule, QuestionnaireError, positive_int, fingerprint
from .mapping import load_mapping


class AnchorSchedule(Schedule):
    """30-form blocks cover every (anchor-2 section, remaining triple).

    Anchor 1, anchor 2 within each eligible section, and each free section have
    independent round-robin positions. Allocation is O(1) in history length.
    This policy is frozen for bank version 2; do not change it in place.
    """
    def __init__(self, rows):
        super().__init__(rows)
        mapping = load_mapping()
        if fingerprint(self.rows) != mapping['source_sha256']:
            raise QuestionnaireError('Anchor schedule requires the exact v2 bank')
        policy = mapping['selection_policy']
        self.anchor1 = policy['anchor_1']['question_ids']
        self.anchor2 = policy['anchor_2']['eligible_question_ids_by_section']
        self.anchor_sections = tuple(s for s in SECTIONS if s in self.anchor2)
        triples = {s: list(combinations([x for x in SECTIONS if x not in (s, 'olfactory_preferences')], 3)) for s in self.anchor_sections}
        self.slots = []
        self.totals = Counter()
        for i in range(30):
            section = self.anchor_sections[i % 3]
            free = triples[section][i // 3]
            self.slots.append((section, free, dict(self.totals)))
            self.totals.update(free)

    def question_ids(self, sequence):
        if not positive_int(sequence):
            raise QuestionnaireError('Sequence must be a positive integer')
        n = sequence - 1
        block, offset = divmod(n, 30)
        section, free, prior = self.slots[offset]
        a2 = self.anchor2[section]
        ids = [self.anchor1[n % len(self.anchor1)], a2[(n // 3) % len(a2)]]
        for s in free:
            group = self.groups[s]
            ids.append(group[(block * self.totals[s] + prior.get(s, 0)) % len(group)])
        # Deterministic rotation; never change already-issued forms on reload.
        shift = n % 5
        return [GENDER_ID, *ids[shift:], *ids[:shift]]

    def random_ids(self):
        section = choice(self.anchor_sections)
        free = sample([s for s in SECTIONS if s not in (section, 'olfactory_preferences')], 3)
        ids = [choice(self.anchor1), choice(self.anchor2[section]), *(choice(self.groups[s]) for s in free)]
        shuffle(ids)
        return [GENDER_ID, *ids]


def schedule_for(rows, version):
    # Legacy versions retain the original scheduling algorithm. Version 2 is
    # reserved for the exact anchored bank; new policies need a new version.
    return AnchorSchedule(rows) if version == 2 else Schedule(rows)
