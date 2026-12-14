"""Immutable answer-to-signal data. No catalog scoring or product selection."""
import json
from copy import deepcopy
from functools import lru_cache

from .bank import BANK_PATHS, DATA_DIR, GENDER_ID, VERSION, QuestionnaireError, fingerprint, read_bank, validate_bank

MAPPING_VERSIONS = {2: 'draft-v2', 3: 'draft-v3', 4: 'draft-v4'}
WEIGHTS = {'strong': 1.0, 'medium': 0.7, 'weak': 0.35, 'research_only': 0.0}
MODES = {'mainAccords': {'any_max'}, 'descriptiveTags': {'any_max'},
         'notes': {'any_present'}, 'sillage': {'target', 'avoid_high'},
         'longevity': {'prefer_higher'}, 'seasonVotes': {'day_night_share'},
         **{'olfactory_preferences.' + k: {'target'} for k in ('temperature', 'sweetness', 'freshness')}}


def require(condition, message):
    if not condition:
        raise QuestionnaireError(message)


def question_shape(q):
    return {k: q[k] for k in ('question_id', 'source_question_id', 'order', 'section', 'topic', 'type', 'question', 'presentation') if k in q} | {
        'options': [{k: o[k] for k in ('value', 'label')} for o in q['options']]}


def validate_mapping(mapping, rows):
    rows = validate_bank(rows)
    version = mapping.get('questionnaire_version')
    require(mapping.get('schema_version') == 1 and type(version) is int and version in MAPPING_VERSIONS
            and mapping.get('mapping_version') == MAPPING_VERSIONS[version], 'Unsupported mapping version')
    require(mapping.get('source_sha256') == fingerprint(rows), 'Mapping bank fingerprint mismatch')
    require(mapping.get('weight_levels') == WEIGHTS, 'Invalid weight levels')
    questions = mapping['questions']
    require([question_shape(q) for q in questions] == rows, 'Mapping question/option mismatch')
    by_id = {q['question_id']: q for q in questions}
    for q in questions:
        for o in q['options']:
            signals = o['signals']
            use = o['matcher_use']
            require(isinstance(signals, list) and use in ('score', 'filter', 'none')
                    and len(signals) == (1 if use == 'score' else 0), 'Invalid signal count/use')
            require((use == 'filter') == (q['question_id'] == GENDER_ID), 'Invalid filter question')
            if use == 'filter':
                require(o.get('allowed_pack_genders') == {'masculine': ['men'], 'feminine': ['women'], 'all': ['men', 'women']}.get(o['value']), 'Invalid gender filter')
            for signal in signals:
                field, mode, values = signal['field'], signal['mode'], signal['values']
                require(mode in MODES.get(field, set()) and signal['polarity'] in ('positive', 'negative'), 'Invalid signal field/mode/polarity')
                require(signal['evidence_level'] in ('strong', 'medium', 'weak') and type(signal['weight']) in (int, float)
                        and signal['weight'] == WEIGHTS[signal['evidence_level']], 'Invalid signal weight')
                require(isinstance(values, list) and (bool(values) != (mode == 'prefer_higher')), 'Invalid signal values')
                require(all(type(v) is int and v > 0 if field == 'notes' else isinstance(v, str) and bool(v.strip()) for v in values), 'Invalid signal value type')
                require(len(set(values)) == len(values), 'Duplicate signal value')
                if mode == 'target':
                    allowed = {'sillage': ('intimate', 'moderate', 'strong', 'enormous'), 'olfactory_preferences.temperature': ('cool', 'neutral', 'warm')}.get(field, ('low', 'medium', 'high'))
                    require(len(values) == 1 and values[0] in allowed, 'Invalid target')
                if mode == 'avoid_high':
                    require(signal['polarity'] == 'negative' and set(values) == {'strong', 'enormous'}, 'Invalid avoidance')
                if mode == 'day_night_share':
                    require(len(values) == 1 and values[0] in ('day', 'night'), 'Invalid time target')
    policy = mapping['selection_policy']
    uses_replacement = version == 4
    unique_sections = not uses_replacement
    policy_version = 'controlled-random-v2' if uses_replacement else 'controlled-random-v1'
    require(policy['version'] == policy_version and policy['fixed_question_id'] == GENDER_ID
            and policy['additional_questions'] == 5 and policy['unique_sections'] is unique_sections
            and policy['remaining']['count'] == 3, 'Invalid allocation policy')
    replacement = {'question_id': 861, 'if_already_selected': 851,
                   'replace_sections': ['personality', 'visual_preferences', 'lifestyle']} if uses_replacement else None
    require(policy.get('direct_olfactory_replacement') == replacement, 'Invalid direct olfactory replacement')
    a1 = policy['anchor_1']; a2 = policy['anchor_2']
    require(a1['section'] == 'olfactory_preferences' and a1['question_ids'] == [q['question_id'] for q in rows if q['section'] == a1['section']], 'Invalid first anchor')
    groups = a2['eligible_question_ids_by_section']
    require(set(groups) == {'desired_identity', 'sensory_preferences', 'fragrance_behavior'}
            and a2['min_medium_or_strong_option_fraction'] == 0.5, 'Invalid second anchor')
    for section, ids in groups.items():
        require(bool(ids) and len(set(ids)) == len(ids), 'Empty/duplicate anchor group')
        for qid in ids:
            require(qid in by_id and by_id[qid]['section'] == section, 'Invalid anchor question')
            opts = by_id[qid]['options']
            require(sum(any(s['evidence_level'] in ('medium', 'strong') for s in o['signals']) for o in opts) / len(opts) >= 0.5, 'Anchor does not meet evidence threshold')
    return mapping


@lru_cache(maxsize=len(MAPPING_VERSIONS))
def _load(version):
    require(type(version) is int and version in MAPPING_VERSIONS, 'No mapping for this bank version')
    path = DATA_DIR / 'questionnaire_mappings' / f'v{version}.json'
    try:
        mapping = json.loads(path.read_text(encoding='utf-8'))
        require(mapping.get('questionnaire_version') == version, 'Mapping does not match the requested bank version')
        return validate_mapping(mapping, read_bank(BANK_PATHS[version]))
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise QuestionnaireError(f'Invalid questionnaire mapping: {exc}') from exc


def load_mapping(version=VERSION):
    """Return a defensive copy of the validated mapping for this bank version."""
    return deepcopy(_load(version))


def build_profile(questions, answers, *, questionnaire_version=VERSION):
    """Six assigned public questions and {str(question_id): option_value}.

    Preserve evidence exactly; no deduplication, scoring, confidence, or fallback
    here. These depend on the candidate pool and belong to the caller's matcher.
    """
    mapping = _load(questionnaire_version)
    by_id = {q['question_id']: q for q in mapping['questions']}
    require(isinstance(questions, list) and len(questions) == 6 and questions[0]['question_id'] == GENDER_ID,
            'Invalid profile form')
    ids = [q['question_id'] for q in questions]
    sections = [q['section'] for q in questions]
    replacement = mapping['selection_policy'].get('direct_olfactory_replacement')
    if replacement:
        require(len(set(ids)) == 6 and len(set(sections)) == 5 and sections.count('olfactory_preferences') == 2
                and replacement['question_id'] in ids, 'Invalid profile form')
    else:
        require(len(set(sections)) == 6, 'Invalid profile form')
    require(isinstance(answers, dict) and set(answers) == {str(qid) for qid in ids}, 'Incomplete or extra answers')
    profile = {'questionnaire_version': questionnaire_version, 'mapping_version': mapping['mapping_version'],
               'mapping_sha256': fingerprint(mapping), 'filters': {}, 'positive_signals': [],
               'negative_signals': [], 'raw_answers': []}
    for q in questions:
        qid = q['question_id']
        require(qid in by_id and q == question_shape(by_id[qid]), 'Profile question differs from mapping')
        value = answers[str(qid)]
        option = next((o for o in by_id[qid]['options'] if o['value'] == value), None)
        require(option is not None, 'Unknown selected option')
        profile['raw_answers'].append({'question_id': qid, 'value': value, 'shown_options': deepcopy(q['options']),
                                       'matcher_use': option['matcher_use']})
        if option['matcher_use'] == 'filter':
            profile['filters']['allowed_pack_genders'] = deepcopy(option['allowed_pack_genders'])
        for signal in option['signals']:
            profile[signal['polarity'] + '_signals'].append({'question_id': qid, 'option_value': value, **deepcopy(signal)})
    return profile
