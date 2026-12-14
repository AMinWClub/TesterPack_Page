"""Staged tester flow. No public endpoint accepts a matcher result.

All mutations use the existing token and Mongo clock checks plus optimistic
concurrency on the selection document. The existing submission intent is the
only route that writes a customer's final products to the order collection.
"""
import logging
from copy import deepcopy
from datetime import timedelta
from time import monotonic
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.errors import PyMongoError

from app import selections as s
from app.services.matcher import pack_allocation, pack_matching
from app.services.matcher.history import clean_pid
from app.services.matcher.pack_catalog import PackCatalog
from app.services.matcher.production_log import MatcherEvents
from .bank import QuestionnaireError
from .mapping import MAPPING_VERSIONS, build_profile
from .flow_rules import complete_answers, split_capacity, valid_answer
from .repository import get_assignment, get_or_assign


def is_v2(selection):
    return selection.get('flow_version') == 2


def purchase_exclusions(order, packs=None):
    raw = order.get('product_id')
    values = raw if isinstance(raw, list) else [raw]
    purchased = {pid for value in values if s.valid_pid(pid := clean_pid(value))}
    if not purchased:
        return purchased
    return pack_allocation.related_pack_pids(pack_matching.load_packs()['packs'] if packs is None else packs, purchased)


def reject_purchases(pids, purchased):
    if purchased.intersection(pids):
        s.fail(422, 'purchased_product', 'عطر خریداری‌شده در این سفارش را نمی‌توانید به پک تستر اضافه کنید.')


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
            "status", "selected_pids", "selected_names", "completed_at", "excluded_alias_pids")}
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


async def write_step(collections, selection, window, fields, *, extra_guard=None):
    updated = await collections['selections'].find_one_and_update(
        {**write_guard(selection, window), **(extra_guard or {})},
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


async def active_flow(db, settings, token, revision, stages, *, linked=None):
    collections, selection, order = linked or await s.linked_order(db, settings, token)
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


async def complete(db, settings, token, revision, *, pack_catalog=None):
    started = monotonic()
    linked = await s.linked_order(db, settings, token)
    if type(revision) is int and has_match_result(linked[1]):
        MatcherEvents(linked[1], started).reused(linked[1])
        return await s.context(db, settings, token)
    collections, selection, window = await active_flow(db, settings, token, revision, {'questionnaire'}, linked=linked)
    form = await form_for(db, selection)
    questionnaire = deepcopy(selection['questionnaire'])
    if not complete_answers(form['questions'], questionnaire['answers']):
        s.fail(422, 'incomplete_questionnaire', 'به تمام سؤال‌ها پاسخ دهید.')
    questionnaire['completed_at'] = window['now']
    matcher = {'status': 'pending', 'answer_revision': questionnaire['revision']}
    if questionnaire['version'] in MAPPING_VERSIONS:
        try:
            matcher['profile'] = build_profile(form['questions'], {k: v['value'] for k, v in questionnaire['answers'].items()},
                                               questionnaire_version=questionnaire['version'])
        except QuestionnaireError:
            s.fail(503, 'questionnaire_unavailable', 'پرسشنامه موقتاً در دسترس نیست.')
    fields = {'questionnaire': questionnaire, 'flow_stage': 'matching', 'matcher': matcher}
    if selection['matcher_count'] == 0:
        fields.update(flow_stage='customer_selection', matcher={**matcher, 'status': 'completed', 'version': 'none',
                      'selected_pids': [], 'completed_at': window['now']}, customer={'selected_pids': []})
    updated = await write_step(collections, selection, window, fields)
    if updated['flow_stage'] == 'matching' and 'profile' in matcher:
        return await run_match(db, settings, token, updated['flow_revision'], pack_catalog=pack_catalog, known_form=form)
    return await s.context(db, settings, token, known_form=form)


async def matcher_input(db, settings, token, revision, *, active=None, known_form=None):
    """Read trusted saved answers and profile for the current matching revision."""
    _, selection, _ = active or await active_flow(db, settings, token, revision, {'matching'})
    form = known_form if known_form is not None and form_matches(selection, known_form) else await form_for(db, selection)
    q = selection['questionnaire']
    if not complete_answers(form['questions'], q['answers']):
        s.fail(409, 'inconsistent_flow', 'پرسشنامه نیاز به بررسی دارد.')
    return {'order_id': selection['order_id'], 'questionnaire_version': q['version'],
            'questions': form['questions'], 'answers': {k: v['value'] for k, v in q['answers'].items()},
            'answer_revision': q['revision'], 'flow_revision': revision, 'required_count': selection['matcher_count'],
            'profile': deepcopy(selection.get('matcher', {}).get('profile')), 'form': form}


async def store_matcher_result(db, settings, token, revision, *, answer_revision, version, pids,
                               metadata=None, lease_id=None, known_form=None):
    """Accept only an internally produced result; never wire this to a client route."""
    linked = await s.linked_order(db, settings, token)
    collections, selection, window = await active_flow(db, settings, token, revision, {'matching'}, linked=linked)
    if (type(answer_revision) is not int or answer_revision != selection['questionnaire']['revision']
            or not isinstance(version, str) or not version.strip() or len(version) > 128):
        s.fail(422, 'invalid_matcher_result', 'نتیجه انتخاب اختصاصی معتبر نیست.')
    s.validate_pids(pids, selection['matcher_count'])
    reject_purchases(pids, purchase_exclusions(linked[2]))
    form = known_form if known_form is not None and form_matches(selection, known_form) else await form_for(db, selection)
    names = await s.product_names(db, pids)
    matcher = {key: value for key, value in selection.get('matcher', {}).items() if key != 'lease'}
    guard = {'matcher.lease.id': lease_id} if lease_id is not None else {'matcher.lease': {'$exists': False}}
    await write_step(collections, selection, window, {'flow_stage': 'customer_selection',
        'matcher': {**matcher, **(metadata or {}), 'status': 'completed', 'version': version, 'answer_revision': answer_revision,
                    'selected_pids': pids, 'selected_names': names, 'completed_at': window['now']},
        'customer': {'selected_pids': []}}, extra_guard=guard)
    return await s.context(db, settings, token, known_form=form)


def has_match_result(selection):
    return is_v2(selection) and selection.get('matcher', {}).get('status') == 'completed'


async def run_match(db, settings, token, revision, *, pack_catalog=None, known_form=None):
    # A browser can repeat a request after losing its response. Reuse its saved
    # match; context handles any conflicts with the purchased perfume.
    started = monotonic()
    linked = await s.linked_order(db, settings, token)
    _, selection, order = linked
    if type(revision) is not int:
        s.fail(422, 'invalid_revision', 'نسخهٔ درخواست معتبر نیست.')
    events = MatcherEvents(selection, started)
    if has_match_result(selection):
        events.reused(selection)
        return await s.context(db, settings, token, known_form=known_form)

    events.emit("matcher_started")
    previous = None
    saved = False
    try:
        active = await active_flow(db, settings, token, revision, {'matching'}, linked=linked)
        collections, selection, window = active
        matcher = selection['matcher']
        if not matcher.get('profile') or selection['matcher_count'] > pack_allocation.MAX_CAPACITY:
            s.fail(409, 'unsupported_matcher_setup', 'تطبیق این سفارش نیاز به بررسی پشتیبانی دارد.')

        # Independent of the public revision. Read the atomic pre-image to
        # distinguish a fresh lease from recovery after an expired one.
        events.stage = "lease"
        lease_id = uuid4().hex
        selections = collections['selections']
        previous = await selections.find_one_and_update({
            **write_guard(selection, window),
            '$or': [{'matcher.lease': {'$exists': False}}, {'matcher.lease.expires_at': {'$lte': window['now']}}],
        }, {'$set': {'matcher': {**matcher, 'lease': {'id': lease_id, 'expires_at': window['now'] + timedelta(seconds=30)}}}},
            return_document=ReturnDocument.BEFORE, collation=s.SIMPLE)
        if previous is None:
            response = await s.context(db, settings, token, known_form=known_form)
            if has_match_result(response['selection']):
                events.reused(response['selection'])
                return response
            if response['selection']['availability'] == 'expired':
                s.expired_error()
            s.fail(409, 'matching_in_progress', 'در حال آماده‌سازی پک هستیم. کمی بعد دوباره بررسی کنید.')
        events.emit("matcher_lease_recovered" if 'lease' in previous['matcher'] else "matcher_lease_acquired")

        events.stage = "scoring"
        inputs = await matcher_input(db, settings, token, revision, active=active, known_form=known_form)
        profile = inputs['profile']
        data = pack_matching.load_packs()
        allowed = profile['filters']['allowed_pack_genders']
        eligible_packs = [pack for pack in data['packs'] if pack['gender'] in allowed]
        events.fields.update(pack_version=data['pack_version'], eligible_pack_count=len(eligible_packs))
        features = await (pack_catalog if pack_catalog is not None else PackCatalog(db)).get()
        result = pack_matching.match(profile, data, features, include_scores=True)
        reasons = ['no_informative_signals'] if result['fallback'] else []
        events.fields.update(informative_signal_count=result['informative_signal_count'],
                             effective_group_count=result['effective_group_count'], matched_pack_id=result['pack_id'],
                             pack_score=result['score'], fallback_reasons=reasons)
        if reasons:
            events.emit("matcher_fallback_triggered")

        events.stage = "availability"
        rows = await s.eligible_products(db, pids=pack_allocation.pack_candidate_pids(eligible_packs))
        available = pack_allocation.available_pack_pids(rows) - purchase_exclusions(order, data['packs'])
        events.stage = "allocation"
        pack_id, score, slots = pack_allocation.allocate_ranked(result, eligible_packs, inputs['required_count'], available, allowed)
        substitutions = [slot for slot in slots if 'replaced_slot_id' in slot or slot['band'] != slot['requested_band']]
        events.fields.update(allocated_pack_id=pack_id, pack_score=score, substitution_count=len(substitutions))
        if pack_id != result['pack_id']:
            reasons = [*reasons, 'matched_pack_unavailable']
            events.fields["fallback_reasons"] = reasons
            events.emit("matcher_fallback_triggered")
            events.emit("matcher_alternative_allocated")

        events.stage = "persistence"
        response = await store_matcher_result(db, settings, token, revision, answer_revision=inputs['answer_revision'],
            version=result['matcher_version'], pids=[slot['pid'] for slot in slots], lease_id=lease_id,
            known_form=inputs['form'], metadata={
                'mapping_version': profile['mapping_version'], 'mapping_sha256': profile['mapping_sha256'],
                'pack_version': result['pack_version'], 'pack_sha256': result['pack_sha256'],
                'allocation_version': pack_allocation.VERSION, 'matched_pack_id': result['pack_id'],
                'allocated_pack_id': pack_id, 'pack_score': score, 'fallback': bool(reasons), 'fallback_reasons': reasons,
                'informative_signal_count': result['informative_signal_count'], 'effective_group_count': result['effective_group_count'],
                'allocations': slots, 'substitutions': substitutions,
                'excluded_alias_pids': pack_allocation.excluded_alias_pids(data['packs'], slots),
            })
        saved = True
        events.stage = "customer_selection"
        events.emit("matcher_completed")
        return response
    except pack_allocation.AllocationUnavailable as exc:
        events.fields["fallback_reasons"] = [*reasons, 'matched_pack_unavailable']
        events.emit("matcher_fallback_triggered", logging.WARNING)
        events.emit("matcher_allocation_failed", logging.WARNING, error_code="pack_unavailable", exception=exc)
        s.fail(503, 'pack_unavailable', 'موجودی پک مناسب کافی نیست. پاسخ‌ها حفظ شده‌اند؛ دوباره تلاش کنید.')
    except s.HTTPException as exc:
        code = exc.detail.get("code") if isinstance(exc.detail, dict) else None
        if code == "matching_in_progress":
            event = "matcher_already_in_progress"
        elif events.stage == "persistence" and code in ("products_unavailable", "invalid_products"):
            event = "matcher_allocation_failed"
        else:
            event = "matcher_execution_failed"
        events.emit(event, logging.WARNING, error_code=code, exception=exc)
        raise
    except PyMongoError as exc:
        events.emit("matcher_execution_failed", logging.WARNING, error_code="database_unavailable", exception=exc)
        raise
    except (pack_matching.PackDataError, OSError) as exc:
        events.emit("matcher_execution_failed", logging.WARNING, error_code="matcher_unavailable", exception=exc)
        s.fail(503, 'matcher_unavailable', 'آماده‌سازی پک موقتاً ممکن نیست. دوباره تلاش کنید.')
    except (KeyError, ValueError) as exc:
        events.emit("matcher_execution_failed", logging.ERROR, error_code="matcher_unavailable", exception=exc)
        s.fail(503, 'matcher_unavailable', 'آماده‌سازی پک موقتاً ممکن نیست. دوباره تلاش کنید.')
    except Exception as exc:
        events.emit("matcher_execution_failed", logging.ERROR, error_code="matcher_unexpected_error", exception=exc)
        s.fail(500, 'matcher_unexpected_error', 'آماده‌سازی پک موقتاً ممکن نیست. دوباره تلاش کنید.')
    finally:
        if previous is not None and not saved:
            try:
                await selections.update_one(
                    {'_id': selection['_id'], 'flow_stage': 'matching', 'matcher.lease.id': lease_id},
                    {'$set': {'matcher': {key: value for key, value in matcher.items() if key != 'lease'}}}, collation=s.SIMPLE)
            except PyMongoError as exc:
                events.stage = "lease"
                events.emit("matcher_lease_release_failed", logging.WARNING, error_code="database_unavailable", exception=exc)


async def replace_purchased_matches(db, matcher, purchased, customer_pids):
    data = pack_matching.load_packs()
    profile = matcher['profile']
    allowed = profile['filters']['allowed_pack_genders']
    packs = [pack for pack in data['packs'] if pack['gender'] in allowed]
    current_pack = next((pack for pack in packs if pack['pack_id'] == matcher['allocated_pack_id']), None)
    previous = matcher['allocations']
    retained = set(matcher['selected_pids']) - purchased
    excluded = purchased | pack_allocation.related_pack_pids(data['packs'], set(customer_pids))
    try:
        if current_pack is None:
            raise pack_allocation.AllocationUnavailable('Saved pack is unavailable')
        rows = await s.eligible_products(db, pids=pack_allocation.pack_candidate_pids([current_pack]))
        available = (pack_allocation.available_pack_pids(rows) - excluded) | retained
        slots = pack_allocation.allocate_pack(current_pack, len(previous), {}, available, previous=previous)
    except pack_allocation.AllocationUnavailable:
        rows = await s.eligible_products(db, pids=pack_allocation.pack_candidate_pids(packs))
        features = await PackCatalog(db).get()
        result = pack_matching.match(profile, data, features, include_scores=True)
        pack_id, score, slots = pack_allocation.allocate_ranked(
            result, packs, len(previous), pack_allocation.available_pack_pids(rows) - excluded, allowed)
        reasons = list(dict.fromkeys([*matcher['fallback_reasons'], 'matched_pack_unavailable']))
        matcher = {**matcher, 'allocated_pack_id': pack_id, 'pack_score': score,
                   'fallback': True, 'fallback_reasons': reasons}

    pids = [slot['pid'] for slot in slots]
    names = dict(zip(matcher['selected_pids'], matcher['selected_names'], strict=True))
    added = [pid for pid in pids if pid not in names]
    names.update(zip(added, await s.product_names(db, added), strict=True))
    return {**matcher, 'selected_pids': pids, 'selected_names': [names[pid] for pid in pids],
            'allocations': slots,
            'substitutions': [slot for slot in slots if 'replaced_slot_id' in slot or slot['band'] != slot['requested_band']],
            'excluded_alias_pids': pack_allocation.excluded_alias_pids(data['packs'], slots)}


async def refresh_purchase_conflicts(db, collections, selection, window, purchased):
    if not purchased or selection['flow_stage'] not in {'customer_selection', 'confirmation'}:
        return selection
    matcher = selection['matcher']
    customer = selection['customer']
    manual = customer['selected_pids']
    kept = [pid for pid in manual if pid not in purchased]
    fields = {}
    if kept != manual:
        names = dict(zip(manual, customer['selected_names'], strict=True))
        customer = {**customer, 'selected_pids': kept, 'selected_names': [names[pid] for pid in kept], 'updated_at': window['now']}
        customer.pop('completed_at', None)
        fields.update(customer=customer, flow_stage='customer_selection')
    if purchased.intersection(matcher['selected_pids']):
        try:
            fields['matcher'] = await replace_purchased_matches(db, matcher, purchased, kept)
        except pack_allocation.AllocationUnavailable:
            s.fail(503, 'pack_unavailable', 'عطر جایگزین برای پک در دسترس نیست. لطفاً دوباره تلاش کنید.')
    return await write_step(collections, selection, window, fields) if fields else selection


async def draft(db, settings, token, revision, pids):
    linked = await s.linked_order(db, settings, token)
    collections, selection, window = await active_flow(db, settings, token, revision, {'customer_selection', 'confirmation'}, linked=linked)
    if not isinstance(pids, list) or len(pids) > selection['customer_count']:
        s.fail(422, 'invalid_count', 'تعداد انتخاب‌ها معتبر نیست.')
    s.validate_pids(pids, len(pids))
    purchased = purchase_exclusions(linked[2])
    reject_purchases(pids, purchased)
    if await refresh_purchase_conflicts(db, collections, selection, window, purchased) is not selection:
        s.fail(409, 'flow_changed', 'انتخاب‌های ذخیره‌شده تغییر کرده‌اند.')
    matcher = selection['matcher']
    if set(pids) & (set(matcher['selected_pids']) | set(matcher.get('excluded_alias_pids', []))):
        s.fail(422, 'duplicate_products', 'عطرهای انتخاب اختصاصی را دوباره انتخاب نکنید.')
    form = await form_for(db, selection)
    customer = deepcopy(selection['customer'])
    if customer['selected_pids'] != pids:
        names = await s.product_names(db, pids)
        customer.update(selected_pids=pids, selected_names=names, updated_at=window['now'])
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


def final_pids(selection, pids, purchased):
    """Client sends only customer PIDs. Frozen matcher result stays server-owned."""
    customer_count, matcher_count = capacities(selection)
    if selection.get('flow_stage') != 'confirmation' or selection.get('matcher', {}).get('status') != 'completed':
        s.fail(409, 'invalid_flow_stage', 'ابتدا مراحل انتخاب را تکمیل کنید.')
    s.validate_pids(pids, customer_count)
    reject_purchases(pids, purchased)
    if pids != selection.get('customer', {}).get('selected_pids'):
        s.fail(409, 'flow_changed', 'انتخاب‌های ذخیره‌شده تغییر کرده‌اند.')
    matcher = selection['matcher']
    if matcher.get('answer_revision') != selection.get('questionnaire', {}).get('revision'):
        s.fail(409, 'inconsistent_flow', 'نتیجه انتخاب اختصاصی نیاز به بررسی دارد.')
    matcher_pids = matcher.get('selected_pids')
    s.validate_pids(matcher_pids, matcher_count)
    if set(pids).intersection(matcher.get('excluded_alias_pids', [])):
        s.fail(422, 'duplicate_products', 'عطرهای انتخاب اختصاصی را دوباره انتخاب نکنید.')
    combined = matcher_pids + pids
    s.validate_pids(combined, customer_count + matcher_count)
    return combined, {'matcher_pids': matcher_pids, 'customer_pids': pids}
