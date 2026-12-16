"""Staged tester flow. No public endpoint accepts a matcher result.

All mutations use the existing token and Mongo clock checks plus optimistic
concurrency on the selection document. The existing submission intent is the
only route that writes a customer's final products to the order collection.
"""
import asyncio
import logging
from copy import deepcopy
from datetime import timedelta
from time import monotonic
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.errors import PyMongoError

from app import selections as s
from app.services.matcher import pack_allocation, pack_matching, selection_allocation
from app.services.matcher.selection_history import excluded_pids, current_exclusions
from app.services.matcher.pack_catalog import PackCatalog
from app.services.matcher.production_log import MatcherEvents
from .bank import QuestionnaireError
from .mapping import MAPPING_VERSIONS, build_profile
from .flow_rules import complete_answers, split_capacity, valid_answer
from .repository import get_assignment, get_or_assign


def is_v2(selection):
    return selection.get('flow_version') == 2


HISTORY_FIELD = 'history_excluded_pids'
HISTORY_TIMEOUT = 1.5
logger = logging.getLogger(__name__)


def mandatory_exclusions(order, packs=None):
    return {pid for pid in current_exclusions(order, packs) if s.valid_pid(pid)}


async def save_history_policy(collections, selection, past, *, relax=False):
    """First snapshot wins. A relaxed policy is never tightened on this link."""
    if selection is None:
        return past
    match = {'_id': selection['_id'], 'order_id': selection['order_id'],
             'token_hash': selection['token_hash'], 'status': 'pending'}
    if not relax:
        match[HISTORY_FIELD] = {'$exists': False}
    try:
        updated = await asyncio.wait_for(collections['selections'].find_one_and_update(
            match, {'$set': {HISTORY_FIELD: sorted(past)}},
            return_document=ReturnDocument.AFTER, collation=s.SIMPLE), timeout=HISTORY_TIMEOUT)
        if updated is None:
            updated = await asyncio.wait_for(collections['selections'].find_one(
                {'_id': selection['_id']}, collation=s.SIMPLE), timeout=HISTORY_TIMEOUT)
        if updated is not None and isinstance(updated.get(HISTORY_FIELD), list):
            past = {pid for pid in updated[HISTORY_FIELD] if s.valid_pid(pid)}
    except (PyMongoError, TimeoutError) as error:
        # The optional policy write must not become a new availability gate.
        logger.warning('Selection history policy write unavailable error_type=%s', type(error).__name__)
        past = set()
    selection[HISTORY_FIELD] = sorted(past)
    return past


async def relax_history(collections, selection, purchased, hard):
    logger.warning('Selection history relaxed order_id=%s', selection['order_id'])
    await save_history_policy(collections, selection, set(), relax=True)
    purchased.intersection_update(hard)


async def purchase_exclusions(db, collections, order, packs=None, *, selection=None):
    hard = mandatory_exclusions(order, packs)
    if selection is not None and isinstance(selection.get(HISTORY_FIELD), list):
        return hard | {pid for pid in selection[HISTORY_FIELD] if s.valid_pid(pid)}
    degraded = False
    try:
        blocked = await asyncio.wait_for(excluded_pids(db, collections['orders'], order, packs=packs),
                                         timeout=HISTORY_TIMEOUT)
        past = {pid for pid in blocked if s.valid_pid(pid)} - hard
        if past and selection is not None:
            # One optional capacity check, not an extra catalog read for each click.
            rows = await asyncio.wait_for(s.eligible_products(db), timeout=HISTORY_TIMEOUT)
            matcher = selection.get('matcher', {})
            fixed = set(matcher.get('selected_pids', [])) | set(matcher.get('excluded_alias_pids', []))
            needed = s.required_count(selection) - len(matcher.get('selected_pids', []))
            base = pack_allocation.available_pack_pids(rows) - hard - fixed
            if len(base) >= needed and len(base - past) < needed:
                past, degraded = set(), True
                logger.warning('Selection history relaxed reason=customer_capacity')
    except Exception as error:
        # Only the optional enrichment is fail-open; never catch request cancellation.
        logger.warning('Selection history unavailable error_type=%s', type(error).__name__)
        past, degraded = set(), True
    if past or degraded or (selection is not None and is_v2(selection)):
        past = await save_history_policy(collections, selection, past)
    return hard | past


def reject_purchases(pids, purchased):
    if purchased.intersection(pids):
        s.fail(422, 'purchased_product', 'عطرهای خریداری‌شده یا تسترهای قبلی را نمی‌توانید دوباره انتخاب کنید.')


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
                               metadata=None, lease_id=None, known_form=None, purchased=None, history_relaxed=False):
    """Accept only an internally produced result; never wire this to a client route."""
    linked = await s.linked_order(db, settings, token)
    collections, selection, window = await active_flow(db, settings, token, revision, {'matching'}, linked=linked)
    if (type(answer_revision) is not int or answer_revision != selection['questionnaire']['revision']
            or not isinstance(version, str) or not version.strip() or len(version) > 128):
        s.fail(422, 'invalid_matcher_result', 'نتیجه انتخاب اختصاصی معتبر نیست.')
    s.validate_pids(pids, selection['matcher_count'])
    if purchased is None:
        purchased = await purchase_exclusions(db, collections, linked[2], selection=selection)
    reject_purchases(pids, purchased | mandatory_exclusions(linked[2]))
    form = known_form if known_form is not None and form_matches(selection, known_form) else await form_for(db, selection)
    names = await s.product_names(db, pids)
    matcher = {key: value for key, value in selection.get('matcher', {}).items() if key != 'lease'}
    guard = {'matcher.lease.id': lease_id} if lease_id is not None else {'matcher.lease': {'$exists': False}}
    await write_step(collections, selection, window, {'flow_stage': 'customer_selection',
        'matcher': {**matcher, **(metadata or {}), 'status': 'completed', 'version': version, 'answer_revision': answer_revision,
                    'selected_pids': pids, 'selected_names': names, 'completed_at': window['now']},
        'customer': {'selected_pids': []},
        **({HISTORY_FIELD: []} if history_relaxed or selection.get(HISTORY_FIELD) == [] else {})}, extra_guard=guard)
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
        # The profile result is frozen before looking at stock or purchase history.
        pack_id, score = result['pack_id'], result['score']
        matched = next(pack for pack in eligible_packs if pack['pack_id'] == pack_id)
        rows = await s.eligible_products(db, pids=pack_allocation.pack_candidate_pids(eligible_packs))
        purchased = await purchase_exclusions(db, collections, order, data['packs'], selection=selection)
        hard = mandatory_exclusions(order, data['packs'])
        events.stage = "allocation"
        async def allocate(excluded):
            return await selection_allocation.allocate_matched(
                db, s.eligible_products, matched, data['packs'], allowed, inputs['required_count'],
                result['perfume_scores'], rows, excluded)
        try:
            slots = await allocate(purchased)
        except pack_allocation.AllocationUnavailable:
            if not purchased - hard:
                raise
            slots = await allocate(hard)
            await relax_history(collections, selection, purchased, hard)
            reasons = [*reasons, 'history_relaxed']
        substitutions = [slot for slot in slots if 'replaced_slot_id' in slot or slot['band'] != slot['requested_band']]
        events.fields.update(allocated_pack_id=pack_id, pack_score=score, substitution_count=len(substitutions))
        if any(slot.get('source') in {'conversion', 'catalog'} for slot in slots):
            reasons = [*reasons, 'matched_pack_shortfall']
        if reasons:
            events.fields["fallback_reasons"] = reasons
            events.emit("matcher_fallback_triggered")

        events.stage = "persistence"
        response = await store_matcher_result(db, settings, token, revision, answer_revision=inputs['answer_revision'],
            version=result['matcher_version'], pids=[slot['pid'] for slot in slots], lease_id=lease_id,
            known_form=inputs['form'], purchased=purchased,
            history_relaxed=selection.get(HISTORY_FIELD) == [], metadata={
                'mapping_version': profile['mapping_version'], 'mapping_sha256': profile['mapping_sha256'],
                'pack_version': result['pack_version'], 'pack_sha256': result['pack_sha256'],
                'allocation_version': pack_allocation.VERSION, 'matched_pack_id': result['pack_id'],
                'allocated_pack_id': pack_id, 'pack_score': score, 'fallback': bool(reasons), 'fallback_reasons': reasons,
                'informative_signal_count': result['informative_signal_count'], 'effective_group_count': result['effective_group_count'],
                'allocations': slots, 'substitutions': substitutions,
                'excluded_alias_pids': selection_allocation.matcher_aliases(data['packs'], slots),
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
    allowed = matcher['profile']['filters']['allowed_pack_genders']
    packs = [pack for pack in data['packs'] if pack['gender'] in allowed]
    # Preserve the actual saved pack for pre-deployment links as well.
    current_pack = next((pack for pack in packs if pack['pack_id'] == matcher['allocated_pack_id']), None)
    if current_pack is None:
        raise pack_allocation.AllocationUnavailable('Saved pack is unavailable')
    previous = matcher['allocations']
    manual_slots = [{'pid': pid} for pid in customer_pids]
    excluded = purchased | set(customer_pids) | set(selection_allocation.matcher_aliases(data['packs'], manual_slots))
    candidates = set(pack_allocation.pack_candidate_pids(packs)) | set(matcher['selected_pids'])
    rows = await s.eligible_products(db, pids=sorted(candidates))
    slots = await selection_allocation.allocate_matched(
        db, s.eligible_products, current_pack, data['packs'], allowed, len(previous), {},
        rows, excluded, previous=previous)
    if any(slot.get('source') in {'conversion', 'catalog'} or slot['band'] in {'conversion', 'catalog'} for slot in slots):
        reasons = list(dict.fromkeys([*matcher.get('fallback_reasons', []), 'matched_pack_shortfall']))
        matcher = {**matcher, 'fallback': True, 'fallback_reasons': reasons}

    pids = [slot['pid'] for slot in slots]
    names = dict(zip(matcher['selected_pids'], matcher['selected_names'], strict=True))
    added = [pid for pid in pids if pid not in names]
    names.update(zip(added, await s.product_names(db, added), strict=True))
    return {**matcher, 'selected_pids': pids, 'selected_names': [names[pid] for pid in pids],
            'allocations': slots,
            'substitutions': [slot for slot in slots if 'replaced_slot_id' in slot or slot['band'] != slot['requested_band']],
            'excluded_alias_pids': selection_allocation.matcher_aliases(data['packs'], slots)}


async def refresh_purchase_conflicts(db, collections, selection, window, purchased, *, order, requested_pids=()):
    if not purchased or selection['flow_stage'] not in {'customer_selection', 'confirmation'}:
        return selection
    matcher = selection['matcher']
    customer = selection['customer']
    manual = customer['selected_pids']
    # History hides suggestions, but cannot revoke a valid customer choice.
    hard = mandatory_exclusions(order)
    kept = [pid for pid in manual if pid not in hard]
    fields = {}
    if kept != manual:
        names = dict(zip(manual, customer['selected_names'], strict=True))
        customer = {**customer, 'selected_pids': kept, 'selected_names': [names[pid] for pid in kept], 'updated_at': window['now']}
        customer.pop('completed_at', None)
        fields.update(customer=customer, flow_stage='customer_selection')
    if purchased.intersection(matcher['selected_pids']):
        try:
            # Do not let an optional repair take a just-requested customer PID.
            reserved = set(kept) | set(requested_pids)
            fields['matcher'] = await replace_purchased_matches(db, matcher, purchased, reserved)
        except Exception as error:
            # Repair is optional when triggered by history. Keep a valid saved
            # pack/draft if the optional replacement cannot be prepared.
            if purchased - hard:
                logger.warning('Selection optional repair unavailable error_type=%s', type(error).__name__)
                await relax_history(collections, selection, purchased, hard)
                return await refresh_purchase_conflicts(db, collections, selection, window, purchased,
                                                        order=order, requested_pids=requested_pids)
            if isinstance(error, pack_allocation.AllocationUnavailable):
                s.fail(503, 'pack_unavailable', 'عطر جایگزین برای پک در دسترس نیست. لطفاً دوباره تلاش کنید.')
            raise
    return await write_step(collections, selection, window, fields) if fields else selection


async def draft(db, settings, token, revision, pids):
    linked = await s.linked_order(db, settings, token)
    collections, selection, window = await active_flow(db, settings, token, revision, {'customer_selection', 'confirmation'}, linked=linked)
    if not isinstance(pids, list) or len(pids) > selection['customer_count']:
        s.fail(422, 'invalid_count', 'تعداد انتخاب‌ها معتبر نیست.')
    s.validate_pids(pids, len(pids))
    # Customer PIDs are subject to mandatory constraints only. The optional
    # history snapshot can be missing, stale or recovered between requests.
    reject_purchases(pids, mandatory_exclusions(linked[2]))
    purchased = await purchase_exclusions(db, collections, linked[2], selection=selection)
    selection = await refresh_purchase_conflicts(db, collections, selection, window, purchased,
                                                 order=linked[2], requested_pids=pids)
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


def final_pids(selection, pids, purchased, *, mandatory):
    """Client sends only customer PIDs. Frozen matcher result stays server-owned."""
    customer_count, matcher_count = capacities(selection)
    if selection.get('flow_stage') != 'confirmation' or selection.get('matcher', {}).get('status') != 'completed':
        s.fail(409, 'invalid_flow_stage', 'ابتدا مراحل انتخاب را تکمیل کنید.')
    s.validate_pids(pids, customer_count)
    reject_purchases(pids, mandatory)
    if pids != selection.get('customer', {}).get('selected_pids'):
        s.fail(409, 'flow_changed', 'انتخاب‌های ذخیره‌شده تغییر کرده‌اند.')
    matcher = selection['matcher']
    if matcher.get('answer_revision') != selection.get('questionnaire', {}).get('revision'):
        s.fail(409, 'inconsistent_flow', 'نتیجه انتخاب اختصاصی نیاز به بررسی دارد.')
    matcher_pids = matcher.get('selected_pids')
    s.validate_pids(matcher_pids, matcher_count)
    reject_purchases(matcher_pids, purchased | mandatory)
    if set(pids).intersection(matcher.get('excluded_alias_pids', [])):
        s.fail(422, 'duplicate_products', 'عطرهای انتخاب اختصاصی را دوباره انتخاب نکنید.')
    combined = matcher_pids + pids
    s.validate_pids(combined, customer_count + matcher_count)
    return combined, {'matcher_pids': matcher_pids, 'customer_pids': pids}
