"""Business conversion outbox and OpenAI adapter; no network calls in checkout."""
import json
import calendar
import hashlib
import os
import re
import time
import uuid
from datetime import datetime, timedelta

import requests
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

PIXEL_DEFAULT = 'L9b1vvZNy7nsAuLZUQDTna'
MAX_EVENT_AGE_MS = 7 * 86400000 - 600000


def enabled(name, default=False):
    return os.getenv(name, str(default)).lower() == 'true'


def pixel_id():
    return os.getenv('OPENAI_ADS_PIXEL_ID', PIXEL_DEFAULT)


def event_id(kind, identifier):
    return 'scrapsa_' + kind + '_' + hashlib.sha256(str(identifier).encode()).hexdigest()


def normalize_email(email):
    value = email.strip().lower() if isinstance(email, str) else ''
    return value if len(value) <= 254 and re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', value) else ''


def browser_user(email=None, customer_id=None):
    """Only supported hashes; never fabricate a pre-registration customer ID."""
    user = {}
    email = normalize_email(email)
    if email:
        user['email_sha256'] = hashlib.sha256(email.encode('utf-8')).hexdigest()
    if customer_id is not None:
        identifier = str(customer_id).strip()
        if identifier:
            user['external_id_sha256'] = hashlib.sha256(identifier.encode('utf-8')).hexdigest()
    return user


def stripe_email(stripe_data):
    details = stripe_data.get('customer_details') or {}
    metadata = stripe_data.get('metadata') or {}
    return normalize_email(details.get('email') or stripe_data.get('customer_email') or metadata.get('email'))


def measurement_allowed(cookies, headers):
    if headers.get('Sec-GPC') == '1' or headers.get('DNT') == '1':
        return False
    preference = cookies.get('scrapsa_measurement_consent')
    if preference == 'denied':
        return False
    return preference == 'granted' or not enabled('OPENAI_ADS_CONSENT_REQUIRED')


def openai_order_event(business_event, context, source_url, identity=None):
    """OpenAI adapter; business-event fields are independent of this API schema."""
    event = {'id': business_event['id'], 'type': 'order_created',
             'timestamp_ms': business_event['occurred_at_ms'],
             'action_source': 'web', 'source_url': source_url,
             'data': {'type': 'contents', 'amount': business_event['amount'],
                      'currency': business_event['currency']}}
    last = context.get('attribution', {}).get('last_touch', {})
    if last.get('oppref'):
        event['oppref'] = last['oppref']
    user = {}
    identity = identity or {}
    if identity.get('email_sha256'):
        user['emails_sha256'] = [identity['email_sha256']]
    if identity.get('external_id_sha256'):
        user['external_ids_sha256'] = [identity['external_id_sha256']]
    if context.get('obref'):
        user['obref'] = context['obref']
    if user:
        event['user'] = user
    return event


def confirm_purchase(collection, stripe_data, context, source_url, customer_id=None):
    """Atomic, idempotent purchase + embedded outbox. Legacy purchases stay untracked."""
    if stripe_data.get('payment_status') != 'paid':
        return None
    collection.create_index('stripe_session_id', unique=True,
                            partialFilterExpression={'stripe_session_id': {'$type': 'string'}})
    sid = stripe_data['id']
    metadata = stripe_data.get('metadata') or {}
    try:
        landing_search = json.loads(metadata.get('landing_search', '{}'))
        if not isinstance(landing_search, dict):
            landing_search = {}
        landing_search = {k: v[:160] for k, v in landing_search.items() if k in ('giro', 'estado', 'municipio') and isinstance(v, str)}
    except (ValueError, TypeError):
        landing_search = {}
    now = datetime.utcnow()
    data = {'landing_search': landing_search, 'stripe_session_id': sid, 'stripe_payment_intent': stripe_data.get('payment_intent'),
            'email': stripe_email(stripe_data),
            'name': metadata.get('name', ''), 'plan': metadata.get('plan', 'estandar'),
            'status': 'paid', 'created_at': now, 'confirmed_at': now,
            'amount_paid': stripe_data.get('amount_total'),
            'currency': str(stripe_data.get('currency') or '').upper(),
            'livemode': stripe_data.get('livemode') is True,
            'terms_acceptance': {'version': metadata.get('terms_version'),
                                 'accepted_at': metadata.get('terms_accepted_at')},
            'attribution': context.get('attribution', {}),
            'measurement_consent': context.get('consent') is True}
    amount = data['amount_paid']
    eligible = (metadata.get('tracking_version') == '1' and data['livemode']
                and data['measurement_consent'] and type(amount) is int and amount > 0
                and len(data['currency']) == 3)
    if eligible:
        eid = event_id('order', sid)
        data['business_event'] = {'id': eid, 'name': 'purchase_paid',
                                  'occurred_at_ms': int(time.time() * 1000),
                                  'amount': amount, 'currency': data['currency']}
        event = openai_order_event(data['business_event'], context, source_url,
                                   browser_user(data['email'], customer_id))
        data['conversion'] = {'event_id': eid, 'pixel_id': pixel_id(), 'event': event,
                              'context_id': context.get('consent_context_id', context.get('_id')), 'status': 'pending',
                              'attempts': 0, 'next_attempt_at': now}
    try:
        collection.update_one({'stripe_session_id': sid}, {'$setOnInsert': data}, upsert=True)
    except DuplicateKeyError:
        pass  # A concurrent confirmation inserted the same session.
    collection.update_one({'stripe_session_id': sid}, {'$set': {'status': 'paid', 'updated_at': now}})
    return collection.find_one({'stripe_session_id': sid})


def browser_order(purchase, contexts=None):
    conversion = (purchase or {}).get('conversion')
    if not conversion or conversion['status'] in ('suppressed', 'expired'):
        return None
    if conversion['event']['timestamp_ms'] < int(time.time() * 1000) - MAX_EVENT_AGE_MS:
        return None
    if contexts is not None:
        try:
            context = contexts.find_one({'_id': conversion.get('context_id')})
        except Exception:
            return None
        if not context or context.get('consent') is not True:
            return None
    user = conversion['event'].get('user', {})
    identity = {}
    if user.get('emails_sha256'):
        identity['email_sha256'] = user['emails_sha256'][0]
    if user.get('external_ids_sha256'):
        identity['external_id_sha256'] = user['external_ids_sha256'][0]
    return {'name': 'order_created', 'data': conversion['event']['data'], 'user': identity,
            'id': conversion['event_id'], 'pixelId': conversion['pixel_id']}


def dispatch_one(collection, contexts, post=None, now=None):
    """Lease one due event across workers. Never log payloads or credentials."""
    if not enabled('OPENAI_ADS_CAPI_ENABLED') or not os.getenv('OPENAI_ADS_CONVERSIONS_API_KEY'):
        return False
    now = now or datetime.utcnow()
    post = post or requests.post
    # A process may die on its final lease. Close that lease once it expires.
    collection.find_one_and_update(
        {'conversion.status': 'sending', 'conversion.attempts': {'$gte': 8},
         'conversion.next_attempt_at': {'$lte': now}},
        {'$set': {'conversion.status': 'failed'}})
    lease = uuid.uuid4().hex
    purchase = collection.find_one_and_update(
        {'conversion.status': {'$in': ['pending', 'sending']},
         'conversion.next_attempt_at': {'$lte': now}, 'conversion.attempts': {'$lt': 8}},
        {'$set': {'conversion.status': 'sending', 'conversion.lease': lease,
                  'conversion.last_attempt_at': now,
                  'conversion.next_attempt_at': now + timedelta(minutes=2)},
         '$inc': {'conversion.attempts': 1}}, return_document=ReturnDocument.AFTER)
    if not purchase:
        return False
    conversion = purchase['conversion']
    match = {'_id': purchase['_id'], 'conversion.lease': lease}
    context = contexts.find_one({'_id': conversion.get('context_id')})
    if not context or context.get('consent') is not True:
        collection.update_one(match, {'$set': {'conversion.status': 'suppressed'}})
        return True
    if conversion['event']['timestamp_ms'] < calendar.timegm(now.utctimetuple()) * 1000 - MAX_EVENT_AGE_MS:
        collection.update_one(match, {'$set': {'conversion.status': 'expired'}})
        return True
    try:
        response = post('https://bzr.openai.com/v1/events',
                        params={'pid': conversion['pixel_id']},
                        headers={'Authorization': 'Bearer ' + os.environ['OPENAI_ADS_CONVERSIONS_API_KEY']},
                        json={'events': [conversion['event']], 'validate_only': False}, timeout=(3, 8))
        status = response.status_code
    except requests.RequestException:
        status = 0
    if 200 <= status < 300:
        fields = {'conversion.status': 'sent', 'conversion.sent_at': now}
    else:
        retry = status in (0, 408, 429) or status >= 500
        fields = {'conversion.status': 'pending' if retry and conversion['attempts'] < 8 else 'failed',
                  'conversion.last_http_status': status,
                  'conversion.next_attempt_at': now + timedelta(seconds=min(3600, 30 * 2 ** conversion['attempts']))}
    collection.update_one(match, {'$set': fields})
    return True
