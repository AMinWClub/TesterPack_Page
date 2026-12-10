"""Staged tester flow. No public endpoint accepts a matcher result.

All mutations use the existing token and Mongo clock checks plus optimistic
concurrency on the selection document. The existing submission intent is the
only route that writes a customer's final products to the order collection.
"""
from copy import deepcopy

from pymongo import ReturnDocument

from app import selections as s
from .bank import QuestionnaireError
from .mapping import build_profile
from .flow_rules import complete_answers, split_capacity, valid_answer
from .repository import get_assignment, get_or_assign


def is_v2(selection):
    return selection.get('flow_version') == 2


def capacities(selection):
    if 'required_count' not in selection:
        s.fail(409, 'inconsistent_flow', 'ظرفیت انتخاب نیاز به بررسی دارد.')
    customer, matcher = split_capacity(s.required_count(selection))
    if (selection.get('customer_count'), selection.get('matcher_count')) != (customer, matcher):
        s.fail(409, 'inconsistent_flow', 'ظرفیت انتخاب نیاز به بررسی دارد.')
    return customer, matcher


def public_state(selection):
    """Only token-scoped flow data; never expose internal IDs, hashes or history."""
    result = {key: selection[key] for key in (
        'flow_version', 'flow_stage', 'flow_revision', 'customer_count', 'matcher_count',
        'questionnaire', 'matcher', 'customer', 'selection_breakdown',
    ) if key in selection}
    if "matcher" in result:
        result["matcher"] = {k: v for k, v in result["matcher"].items() if k in (
            "status", "version", "answer_revision", "selected_pids", "completed_at")}
    return result


async def record_open(collections, selection):
    # Old links/receipts cannot establish a historical first open. New links of
    # BOTH flow versions are tracked; never touch an existing opened_at value.
    if selection.get('flow_version') not in (1, 2) or 'opened_at' in selection:
        return
    await collections['selections'].update_one({
        '_id': selection['_id'], 'token_hash': selection['token_hash'],
        'opened_at': {'$exists': False},
    }, {'$currentDate': {'opened_at': True}}, collation=s.SIMPLE)


def form_matches(selection, form):
    saved = selection.get('questionnaire')
    return (selection['flow_stage'] != 'not_started' and isinstance(saved, dict)
            and saved.get('version') == form['questionnaire_version']
            and saved.get('question_ids') == form['question_ids'])


async def form_for(db, selection):
    try:
        load = get_or_assign if selection['flow_stage'] == 'not_started' else get_assignment
        form = await load(db, selection['order_id'])
    except QuestionnaireError:
        s.fail(503, 'questionnaire_unavailable', 'پرسشنامه موقتاً در دسترس نیست.')
    if selection['flow_stage'] != 'not_started' and not form_matches(selection, form):
        s.fail(409, 'inconsistent_flow', 'پرسشنامه نیاز به بررسی دارد.')
    return form


def write_guard(selection, window):
    return {'_id': selection['_id'], 'order_id': selection['order_id'],
            'token_hash': selection['token_hash'], 'status': 'pending', 'flow_version': 2,
            'flow_revision': selection['flow_revision'], 'flow_stage': selection['flow_stage'],
            '$expr': s.deadline_guard(window)}


async def write_step(collections, selection, window, fields):
    updated = await collections['selections'].find_one_and_update(
        write_guard(selection, window),
        {'$set': {**fields, 'flow_revision': selection['flow_revision'] + 1},
         '$currentDate': {'updated_at': True}},
        return_document=ReturnDocument.AFTER, collation=s.SIMPLE)
    if updated is None:
        s.fail(409, 'flow_changed', 'وضعیت تغییر کرده است؛ صفحه را دوباره بررسی کنید.')
    return updated


async def initialize(db, collections, selection, window):
    capacities(selection)
    form = await form_for(db, selection)
    if selection['flow_stage'] == 'not_started':
        try:
            selection = await write_step(collections, selection, window, {
                'flow_stage': 'questionnaire',
                'questionnaire': {'version': form['questionnaire_version'],
                                  'question_ids': form['question_ids'], 'answers': {}, 'revision': 0},
            })
        except s.HTTPException as exc:
            if exc.detail.get('code') != 'flow_changed':
                raise
            # Two initial contexts may share one assignment. Return the winner;
            # never allocate a second form or overwrite its saved answers.
            latest = await s.timed_selection(collections, {'_id': selection['_id']})
            if not latest or latest.get('flow_stage') == 'not_started':
                raise
            selection = latest
    return selection, form


async def active_flow(db, settings, token, revision, stages):
    collections, selection, order = await s.linked_order(db, settings, token)
    if not is_v2(selection) or selection['status'] != 'pending':
        s.fail(409, 'invalid_flow', 'این مرحله برای سفارش در دسترس نیست.')
    capacities(selection)
    window = await s.link_window(collections, selection, settings)
    s.require_active(window)
    s.require_pending(order)
    if 'recommended_products' in order or s.ORDER_MARKER in order:
        s.existing_order_error()
    if selection['flow_stage'] not in stages:
        s.fail(409, 'invalid_flow_stage', 'ابتدا مرحله قبلی را تکمیل کنید.')
    if type(revision) is not int or revision != selection['flow_revision']:
        s.fail(409, 'flow_changed', 'وضعیت تغییر کرده است؛ صفحه را دوباره بررسی کنید.')
    return collections, selection, window


async def answer(db, settings, token, revision, question_id, value):
    collections, selection, window = await active_flow(db, settings, token, revision, {'questionnaire'})
    form = await form_for(db, selection)
    if not valid_answer(form['questions'], question_id, value):
        s.fail(422, 'invalid_answer', 'سؤال یا گزینه معتبر نیست.')
    questionnaire = deepcopy(selection['questionnaire'])
    key = str(question_id)
    if questionnaire['answers'].get(key, {}).get('value') != value:
        questionnaire['answers'][key] = {'value': value, 'answered_at': window['now']}
        questionnaire['revision'] += 1
        questionnaire.setdefault('started_at', window['now'])
        await write_step(collections, selection, window, {'questionnaire': questionnaire})
    return await s.context(db, settings, token, known_form=form)


async def complete(db, settings, token, revision):
    collections, selection, window = await active_flow(db, settings, token, revision, {'questionnaire'})
    form = await form_for(db, selection)
    questionnaire = deepcopy(selection['questionnaire'])
    if not complete_answers(form['questions'], questionnaire['answers']):
        s.fail(422, 'incomplete_questionnaire', 'به تمام سؤال‌ها پاسخ دهید.')
    questionnaire['completed_at'] = window['now']
    matcher = {'status': 'pending', 'answer_revision': questionnaire['revision']}
    if questionnaire['version'] == 2:
        try:
            matcher['profile'] = build_profile(form['questions'], {k: v['value'] for k, v in questionnaire['answers'].items()}, questionnaire_version=2)
        except QuestionnaireError:
            s.fail(503, 'questionnaire_unavailable', 'پرسشنامه موقتاً در دسترس نیست.')
    fields = {'questionnaire': questionnaire, 'flow_stage': 'matching', 'matcher': matcher}
    if selection['matcher_count'] == 0:
        fields.update(flow_stage='customer_selection', matcher={**matcher, 'status': 'completed', 'version': 'none',
                      'selected_pids': [], 'completed_at': window['now']}, customer={'selected_pids': []})
    await write_step(collections, selection, window, fields)
    return await s.context(db, settings, token, known_form=form)


async def matcher_input(db, settings, token, revision):
    """Trusted internal integration seam. No matching algorithm yet."""
    _, selection, _ = await active_flow(db, settings, token, revision, {'matching'})
    form = await form_for(db, selection)
    q = selection['questionnaire']
    if not complete_answers(form['questions'], q['answers']):
        s.fail(409, 'inconsistent_flow', 'پرسشنامه نیاز به بررسی دارد.')
    return {'order_id': selection['order_id'], 'questionnaire_version': q['version'],
            'questions': form['questions'], 'answers': {k: v['value'] for k, v in q['answers'].items()},
            'answer_revision': q['revision'], 'flow_revision': revision, 'required_count': selection['matcher_count'],
            'profile': deepcopy(selection.get('matcher', {}).get('profile'))}


async def store_matcher_result(db, settings, token, revision, *, answer_revision, version, pids):
    """Accept only an internally produced result; never wire this to a client route."""
    collections, selection, window = await active_flow(db, settings, token, revision, {'matching'})
    if (type(answer_revision) is not int or answer_revision != selection['questionnaire']['revision']
            or not isinstance(version, str) or not version.strip() or len(version) > 128):
        s.fail(422, 'invalid_matcher_result', 'نتیجه انتخاب اختصاصی معتبر نیست.')
    s.validate_pids(pids, selection['matcher_count'])
    form = await form_for(db, selection)
    # Temporary catalog eligibility boundary, same as the final write.
    await s.product_names(db, pids)
    await write_step(collections, selection, window, {'flow_stage': 'customer_selection',
        'matcher': {**selection.get('matcher', {}), 'status': 'completed', 'version': version, 'answer_revision': answer_revision,
                    'selected_pids': pids, 'completed_at': window['now']}, 'customer': {'selected_pids': []}})
    return await s.context(db, settings, token, known_form=form)


async def draft(db, settings, token, revision, pids):
    collections, selection, window = await active_flow(db, settings, token, revision, {'customer_selection', 'confirmation'})
    if not isinstance(pids, list) or len(pids) > selection['customer_count']:
        s.fail(422, 'invalid_count', 'تعداد انتخاب‌ها معتبر نیست.')
    s.validate_pids(pids, len(pids))
    if set(pids) & set(selection['matcher']['selected_pids']):
        s.fail(422, 'duplicate_products', 'عطرهای انتخاب اختصاصی را دوباره انتخاب نکنید.')
    form = await form_for(db, selection)
    customer = deepcopy(selection['customer'])
    if customer['selected_pids'] != pids:
        await s.product_names(db, pids)
        customer.update(selected_pids=pids, updated_at=window['now'])
        if pids:
            customer.setdefault('started_at', window['now'])
        if len(pids) == selection['customer_count']:
            customer['completed_at'] = window['now']
            stage = 'confirmation'
        else:
            customer.pop('completed_at', None)
            stage = 'customer_selection'
        await write_step(collections, selection, window, {'customer': customer, 'flow_stage': stage})
    return await s.context(db, settings, token, known_form=form)


def final_pids(selection, pids):
    """Client sends only customer PIDs. Frozen matcher result stays server-owned."""
    customer_count, matcher_count = capacities(selection)
    if selection.get('flow_stage') != 'confirmation' or selection.get('matcher', {}).get('status') != 'completed':
        s.fail(409, 'invalid_flow_stage', 'ابتدا مراحل انتخاب را تکمیل کنید.')
    s.validate_pids(pids, customer_count)
    if pids != selection.get('customer', {}).get('selected_pids'):
        s.fail(409, 'flow_changed', 'انتخاب‌های ذخیره‌شده تغییر کرده‌اند.')
    matcher = selection['matcher']
    if matcher.get('answer_revision') != selection.get('questionnaire', {}).get('revision'):
        s.fail(409, 'inconsistent_flow', 'نتیجه انتخاب اختصاصی نیاز به بررسی دارد.')
    matcher_pids = matcher.get('selected_pids')
    s.validate_pids(matcher_pids, matcher_count)
    combined = matcher_pids + pids
    s.validate_pids(combined, customer_count + matcher_count)
    return combined, {'matcher_pids': matcher_pids, 'customer_pids': pids}
