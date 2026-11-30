import copy
import json
import os
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from tracking_store import Store
from services import conversion_tracking as tracking
with patch('threading.Thread.start'):
    import app as application


def config(response):
    html = response.get_data(as_text=True)
    match = re.search(r'id="scrapsa-tracking-config">(.*?)</script>', html, re.S)
    return json.loads(match.group(1)) if match else None


class TrackingTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {'OPENAI_ADS_CAPI_ENABLED': 'true',
            'APP_BASE_URL': 'http://localhost',
            'OPENAI_ADS_CONVERSIONS_API_KEY': 'unit-test-key', 'OPENAI_ADS_DEBUG': 'false',
            'OPENAI_ADS_CONSENT_REQUIRED': 'false', 'OPENAI_ADS_PIXEL_ID': tracking.PIXEL_DEFAULT})
        self.env.start(); self.addCleanup(self.env.stop)
        self.purchases, self.contexts = Store(), Store()
        self.contexts.update_one({'_id': 'ctx'}, {'$set': {'consent': True,
            'obref': 'browser-ref', 'attribution': {'first_touch': {'utm_source': 'first'},
            'last_touch': {'oppref': 'original-click', 'gclid': 'not-for-openai'}}}}, upsert=True)
        for key, value in [('purchases_col', self.purchases), ('tracking_contexts_col', self.contexts),
                           ('users_col', Mock(find_one=Mock(return_value=None)))]:
            p = patch.object(application, key, value); p.start(); self.addCleanup(p.stop)
        application.app.config.update(TESTING=True, SECRET_KEY='tracking-tests')
        self.client = application.app.test_client()
        self.stripe = {'id': 'cs_live_123', 'livemode': True, 'payment_status': 'paid',
            'amount_total': 52000, 'currency': 'mxn', 'metadata': {
                'tracking_version': '1', 'tracking_context_id': 'ctx', 'email': 'private@example.com'}}

    def confirm(self, data=None):
        return application.process_paid_checkout(data or self.stripe)

    def test_landing_and_offer_are_separate_and_debug_is_off(self):
        cfg = config(self.client.get('/'))
        self.assertEqual([e['name'] for e in cfg['events']], ['page_viewed', 'contents_viewed'])
        self.assertTrue(cfg['events'][1]['offer'])
        self.assertFalse(cfg['debug'])

    def test_checkout_load_and_reload_are_not_checkout_started(self):
        for _ in range(2):
            cfg = config(self.client.get('/checkout'))
            self.assertEqual([e['name'] for e in cfg['events']], ['page_viewed'])

    def test_checkout_keeps_attribution_through_stripe_metadata(self):
        self.client.get('/?utm_source=ads&oppref=abc')
        with self.client.session_transaction() as session:
            cid = session['tracking_context_id']
        with patch.object(application.stripe, 'api_key', 'test'), patch.object(application.stripe.checkout.Session, 'create', return_value=SimpleNamespace(url='https://stripe.example')) as create:
            self.assertEqual(self.client.post('/checkout', data={'accept_terms': 'yes', 'name': 'Ana', 'email': 'ana@example.com'}).status_code, 303)
        snapshot_id = create.call_args.kwargs['metadata']['tracking_context_id']
        snapshot = self.contexts.find_one({'_id': snapshot_id})
        self.assertEqual(snapshot['consent_context_id'], cid)
        self.assertEqual(snapshot['attribution']['last_touch']['oppref'], 'abc')
        self.client.get('/?utm_source=new&oppref=new')
        self.assertEqual(self.contexts.find_one({'_id': snapshot_id})['attribution']['last_touch']['oppref'], 'abc')
        self.assertEqual(self.contexts.find_one({'_id': cid})['attribution']['last_touch']['oppref'], 'new')

    def test_paid_order_amount_currency_identity_and_privacy(self):
        purchase = self.confirm()
        event = purchase['conversion']['event']
        self.assertEqual(event['data'], {'type': 'contents', 'amount': 52000, 'currency': 'MXN'})
        self.assertEqual(event['oppref'], 'original-click')
        self.assertEqual(event['user']['obref'], 'browser-ref')
        self.assertEqual(event['user']['emails_sha256'], [tracking.browser_user('private@example.com')['email_sha256']])
        self.assertNotIn('gclid', json.dumps(event))
        self.assertNotIn('private@example.com', json.dumps(event))
        self.assertEqual(tracking.browser_order(purchase)['id'], event['id'])
        self.stripe.update(id='cs_live_other', amount_total=12345, currency='usd')
        self.assertEqual(self.confirm()['conversion']['event']['data']['amount'], 12345)

    def test_unpaid_rejected_pending_and_cancelled_do_not_convert(self):
        for status in ('unpaid', 'no_payment_required', 'pending', 'failed', 'canceled'):
            self.assertIsNone(self.confirm({**self.stripe, 'payment_status': status}))
        self.assertEqual(self.purchases.docs, [])

    def test_test_mode_is_not_a_real_conversion(self):
        self.assertNotIn('conversion', self.confirm({**self.stripe, 'livemode': False}))

    def test_missing_live_flag_and_legacy_orders_are_not_tracked(self):
        data = copy.deepcopy(self.stripe); data.pop('livemode')
        self.assertNotIn('conversion', self.confirm(data))
        data.update(id='legacy', livemode=True, metadata={})
        self.assertNotIn('conversion', self.confirm(data))

    def test_historical_existing_purchase_is_not_backfilled(self):
        self.purchases.update_one({'stripe_session_id': self.stripe['id']}, {'$set': {'status': 'paid'}}, upsert=True)
        self.assertNotIn('conversion', self.confirm())

    def test_webhook_duplicates_and_concurrent_success_share_one_outbox(self):
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(lambda _: self.confirm(), range(12)))
        self.assertEqual(len(self.purchases.docs), 1)
        self.assertEqual(len({r['conversion']['event_id'] for r in results}), 1)
        self.assertEqual(len({r['conversion']['event']['timestamp_ms'] for r in results}), 1)

    def test_signed_webhook_without_browser_and_async_payments(self):
        for kind in ('checkout.session.completed', 'checkout.session.async_payment_succeeded'):
            with patch.object(application, 'STRIPE_WEBHOOK_SECRET', 'test'), patch.object(application.stripe.Webhook, 'construct_event', return_value={'type': kind, 'data': {'object': self.stripe}}):
                response = self.client.post('/webhooks/stripe', data=b'{}')
            self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.purchases.docs), 1)
        self.assertEqual(self.purchases.docs[0]['conversion']['status'], 'pending')

    def test_invalid_signature_does_not_confirm(self):
        with patch.object(application, 'STRIPE_WEBHOOK_SECRET', 'test'), patch.object(application.stripe.Webhook, 'construct_event', side_effect=ValueError):
            self.assertEqual(self.client.post('/webhooks/stripe').status_code, 400)
        self.assertEqual(self.purchases.docs, [])

    def test_api_timeout_retry_and_success_keep_event_id_and_timestamp(self):
        self.confirm(); now = datetime.utcnow()
        post = Mock(side_effect=requests.Timeout)
        self.assertTrue(tracking.dispatch_one(self.purchases, self.contexts, post=post, now=now))
        first = copy.deepcopy(post.call_args.kwargs['json'])
        self.assertFalse(tracking.dispatch_one(self.purchases, self.contexts, post=post, now=now))
        post.side_effect = None; post.return_value = SimpleNamespace(status_code=200)
        tracking.dispatch_one(self.purchases, self.contexts, post=post, now=now + timedelta(minutes=2))
        self.assertEqual(first, post.call_args.kwargs['json'])
        self.assertEqual(self.purchases.docs[0]['conversion']['status'], 'sent')
        self.assertEqual(self.purchases.docs[0]['conversion']['attempts'], 2)
        self.assertEqual(post.call_args.kwargs['timeout'], (3, 8))

    def test_permanent_error_stops_and_rate_limit_retries(self):
        self.confirm()
        tracking.dispatch_one(self.purchases, self.contexts, post=Mock(return_value=SimpleNamespace(status_code=400)))
        self.assertEqual(self.purchases.docs[0]['conversion']['status'], 'failed')
        self.stripe['id'] = 'rate-limit'; self.confirm()
        tracking.dispatch_one(self.purchases, self.contexts, post=Mock(return_value=SimpleNamespace(status_code=429)))
        self.assertEqual(self.purchases.docs[1]['conversion']['status'], 'pending')

    def test_missing_credentials_and_disabled_capi_leave_queue_pending(self):
        self.confirm(); post = Mock()
        for settings in ({'OPENAI_ADS_CONVERSIONS_API_KEY': ''}, {'OPENAI_ADS_CAPI_ENABLED': 'false'}):
            with patch.dict(os.environ, settings):
                self.assertFalse(tracking.dispatch_one(self.purchases, self.contexts, post=post))
        post.assert_not_called()
        self.assertEqual(self.purchases.docs[0]['conversion']['status'], 'pending')

    def test_final_crashed_lease_is_closed_without_resending(self):
        self.confirm()
        self.purchases.update_one({'stripe_session_id': self.stripe['id']}, {'$set': {
            'conversion.status': 'sending', 'conversion.attempts': 8,
            'conversion.next_attempt_at': datetime.utcnow() - timedelta(minutes=1)}})
        post = Mock()
        tracking.dispatch_one(self.purchases, self.contexts, post=post)
        post.assert_not_called()
        self.assertEqual(self.purchases.docs[0]['conversion']['status'], 'failed')

    def test_expired_event_is_not_resent_with_a_fresh_timestamp(self):
        self.confirm()
        post = Mock()
        tracking.dispatch_one(self.purchases, self.contexts, post=post,
                              now=datetime.utcnow() + timedelta(days=7))
        post.assert_not_called()
        self.assertEqual(self.purchases.docs[0]['conversion']['status'], 'expired')

    def test_consent_endpoint_rejects_cross_origin_and_honors_gpc(self):
        with self.client.session_transaction() as session:
            session['tracking_context_id'] = 'ctx'
        response = self.client.post('/tracking/consent', json={'granted': False},
                                    headers={'Origin': 'https://external.example'})
        self.assertEqual(response.status_code, 403)
        response = self.client.post('/tracking/consent', json={'granted': True},
                                    headers={'Origin': 'http://localhost', 'Sec-GPC': '1'})
        self.assertFalse(response.json['granted'])
        self.assertFalse(self.contexts.find_one({'_id': 'ctx'})['consent'])

    def test_worker_lease_prevents_concurrent_delivery(self):
        self.confirm(); post = Mock(return_value=SimpleNamespace(status_code=200))
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(lambda _: tracking.dispatch_one(self.purchases, self.contexts, post=post), range(8)))
        self.assertEqual(post.call_count, 1)

    def test_consent_denial_blocks_browser_and_server(self):
        self.client.set_cookie('scrapsa_measurement_consent', 'denied')
        self.assertFalse(config(self.client.get('/'))['consent'])
        self.contexts.update_one({'_id': 'ctx'}, {'$set': {'consent': False}})
        self.assertNotIn('conversion', self.confirm())

    def test_revocation_suppresses_queued_purchase(self):
        self.confirm()
        self.contexts.update_one({'_id': 'ctx'}, {'$set': {'consent': False}})
        self.assertIsNone(tracking.browser_order(self.purchases.docs[0], self.contexts))
        post = Mock()
        tracking.dispatch_one(self.purchases, self.contexts, post=post)
        post.assert_not_called()
        self.assertEqual(self.purchases.docs[0]['conversion']['status'], 'suppressed')

    def test_consent_required_and_privacy_signals(self):
        with patch.dict(os.environ, {'OPENAI_ADS_CONSENT_REQUIRED': 'true'}):
            self.assertFalse(config(self.client.get('/'))['consent'])
            self.client.set_cookie('scrapsa_measurement_consent', 'granted')
            self.assertTrue(config(self.client.get('/'))['consent'])
        self.assertFalse(config(self.client.get('/', headers={'Sec-GPC': '1'}))['consent'])
        self.assertFalse(config(self.client.get('/', headers={'DNT': '1'}))['consent'])

    def test_attribution_first_last_empty_and_original_click(self):
        self.client.get('/?utm_source=first&oppref=Original%2BID&gclid=other')
        self.client.get('/checkout?utm_source=last&oppref=')
        with self.client.session_transaction() as session:
            cid = session['tracking_context_id']
            self.assertNotIn('ads_attribution', session)
        attribution = self.contexts.find_one({'_id': cid})['attribution']
        self.assertEqual(attribution['first_touch']['utm_source'], 'first')
        self.assertEqual(attribution['last_touch']['utm_source'], 'last')
        self.assertEqual(attribution['last_touch']['oppref'], 'Original+ID')

    def test_registration_only_after_insert_and_not_on_rejected_form(self):
        self.confirm()
        with self.client.session_transaction() as session:
            session['purchase_verified'] = {'verified': True, 'stripe_session_id': self.stripe['id'], 'email': 'ana@example.com'}
        users = Mock(); users.find_one.return_value = None
        users.insert_one.return_value = SimpleNamespace(inserted_id='new-user')
        with patch.object(application, 'users_col', users), patch.object(application, 'log_audit'), patch.object(application.stripe, 'api_key', 'test'):
            self.assertNotIn('registration_completed', self.client.get('/register').get_data(as_text=True))
            rejected = self.client.post('/register', data={'email': 'ana@example.com', 'password': 'short'})
            self.assertNotIn('registration_completed', rejected.get_data(as_text=True))
            users.insert_one.assert_not_called()
            result = self.client.post('/register', data={'email': 'ana@example.com', 'password': 'long-password', 'confirm_password': 'long-password'})
            self.assertEqual(result.status_code, 302)
            cfg = config(self.client.get('/app'))
            self.assertEqual([e['name'] for e in cfg['events']], ['registration_completed'])
            self.assertEqual(cfg['user'], tracking.browser_user('ana@example.com', 'new-user'))
            self.assertEqual(cfg['events'][0]['user'], cfg['user'])
            self.assertEqual(cfg['events'][0]['id'], tracking.event_id('registration', self.stripe['id']))
            self.assertIsNone(config(self.client.get('/app')))

    def test_success_reload_reuses_order_and_does_not_call_api(self):
        data = copy.deepcopy(self.stripe)
        class StripeSession(dict):
            payment_status = 'paid'
        with patch.object(application.stripe, 'api_key', 'test'), patch.object(application.stripe.checkout.Session, 'retrieve', return_value=StripeSession(data)), patch.object(application, 'send_purchase_confirmation', return_value=True), patch.object(tracking.requests, 'post') as post:
            for _ in range(2):
                response = self.client.get('/checkout/success?session_id=' + data['id'], follow_redirects=True)
                order = next(e for e in config(response)['events'] if e['name'] == 'order_created')
                self.assertEqual(order['id'], self.purchases.docs[0]['conversion']['event_id'])
            post.assert_not_called()
        self.assertEqual(len(self.purchases.docs), 1)

    def test_webhook_and_success_routes_confirm_concurrently(self):
        class StripeSession(dict):
            payment_status = 'paid'
        event = {'type': 'checkout.session.completed', 'data': {'object': self.stripe}}
        def webhook():
            with application.app.test_client() as client:
                return client.post('/webhooks/stripe', data=b'{}').status_code
        def success():
            with application.app.test_client() as client:
                return client.get('/checkout/success?session_id=' + self.stripe['id']).status_code
        with patch.object(application, 'STRIPE_WEBHOOK_SECRET', 'test'), \
             patch.object(application.stripe, 'api_key', 'test'), \
             patch.object(application.stripe.Webhook, 'construct_event', return_value=event), \
             patch.object(application.stripe.checkout.Session, 'retrieve', return_value=StripeSession(self.stripe)), \
             patch.object(application, 'send_purchase_confirmation', return_value=True):
            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(lambda operation: operation(), (webhook, success)))
        self.assertEqual(results, [200, 302])
        self.assertEqual(len(self.purchases.docs), 1)
        self.assertEqual(self.purchases.docs[0]['conversion']['attempts'], 0)

    def test_identity_hashing_normalizes_email_and_preserves_external_id_case(self):
        import hashlib
        expected = hashlib.sha256('ana@example.com'.encode()).hexdigest()
        self.assertEqual(tracking.browser_user('  ANA@Example.COM  ')['email_sha256'], expected)
        identity = tracking.browser_user('josé@example.com', ' Customer-A ')
        self.assertEqual(identity['external_id_sha256'], hashlib.sha256(b'Customer-A').hexdigest())
        self.assertNotEqual(identity['external_id_sha256'], tracking.browser_user(customer_id='customer-a')['external_id_sha256'])
        self.assertEqual(identity['email_sha256'], hashlib.sha256('josé@example.com'.encode('utf-8')).hexdigest())
        for invalid in (None, '', 'invalid', 'a b@example.com', 'a' * 255 + '@example.com'):
            self.assertNotIn('email_sha256', tracking.browser_user(invalid))
        self.assertEqual(tracking.browser_user(customer_id='   '), {})

    def test_stripe_validated_details_take_precedence_and_match_both_channels(self):
        self.stripe['customer_details'] = {'email': '  ANA@Example.COM '}
        application.users_col.find_one.return_value = {'_id': 'Customer-A'}
        purchase = self.confirm()
        expected = tracking.browser_user('ana@example.com', 'Customer-A')
        application.users_col.find_one.assert_called_once_with({'username': 'ana@example.com'}, {'_id': 1})
        user = purchase['conversion']['event']['user']
        self.assertEqual(user['emails_sha256'], [expected['email_sha256']])
        self.assertEqual(user['external_ids_sha256'], [expected['external_id_sha256']])
        self.assertEqual(user['obref'], 'browser-ref')
        self.assertEqual(tracking.browser_order(purchase, self.contexts)['user'], expected)
        serialized = json.dumps(purchase['conversion']['event'])
        for raw in ('ANA@Example.COM', 'ana@example.com', 'Customer-A', 'private@example.com'):
            self.assertNotIn(raw, serialized)
        application.users_col.insert_one.assert_not_called()

    def test_new_customer_has_email_hash_without_fabricated_external_id(self):
        purchase = self.confirm()
        user = purchase['conversion']['event']['user']
        self.assertIn('emails_sha256', user)
        self.assertNotIn('external_ids_sha256', user)
        self.assertNotIn('external_id_sha256', tracking.browser_order(purchase)['user'])
        application.users_col.insert_one.assert_not_called()

    def test_identity_is_snapshotted_and_retry_does_not_enrich_or_replay_history(self):
        self.confirm()
        original = copy.deepcopy(self.purchases.docs[0]['conversion'])
        application.users_col.find_one.return_value = {'_id': 'Customer-Created-Later'}
        self.confirm()
        self.assertEqual(original, self.purchases.docs[0]['conversion'])
        post = Mock(return_value=SimpleNamespace(status_code=200))
        tracking.dispatch_one(self.purchases, self.contexts, post=post)
        self.assertEqual(post.call_args.kwargs['json']['events'][0], original['event'])
        self.assertNotIn('external_ids_sha256', post.call_args.kwargs['json']['events'][0]['user'])
        self.assertFalse(tracking.dispatch_one(self.purchases, self.contexts, post=post))
        self.assertEqual(post.call_count, 1)

    def test_config_only_contains_hashes_and_omits_them_without_consent(self):
        with self.client.session_transaction() as session:
            session['user_id'] = 'Customer-A'
            session['username'] = 'ANA@example.com'
        cfg = config(self.client.get('/checkout'))
        self.assertEqual(cfg['user'], tracking.browser_user('ana@example.com', 'Customer-A'))
        for raw in ('ANA@example.com', 'Customer-A'):
            self.assertNotIn(raw, json.dumps(cfg))
        for headers in ({'Sec-GPC': '1'}, {'DNT': '1'}):
            self.assertEqual(config(self.client.get('/checkout', headers=headers))['user'], {})
        self.client.set_cookie('scrapsa_measurement_consent', 'denied')
        self.assertEqual(config(self.client.get('/checkout'))['user'], {})

    def test_denied_consent_skips_identity_lookup_and_purchase_identifiers(self):
        self.contexts.update_one({'_id': 'ctx'}, {'$set': {'consent': False}})
        purchase = self.confirm()
        application.users_col.find_one.assert_not_called()
        self.assertNotIn('conversion', purchase)
        with self.client.session_transaction() as session:
            session['tracking_events'] = [{'name': 'registration_completed', 'data': {'type': 'customer_action'},
                'user': tracking.browser_user('ana@example.com', 'Customer-A')}]
            session['user_id'] = 'Customer-A'
        self.client.set_cookie('scrapsa_measurement_consent', 'denied')
        cfg = config(self.client.get('/app'))
        self.assertEqual(cfg['user'], {})
        self.assertNotIn('user', cfg['events'][0])

    def test_identity_lookup_failure_does_not_block_purchase_and_logs_no_pii(self):
        application.users_col.find_one.side_effect = RuntimeError('private@example.com Customer-A')
        with self.assertLogs(application.app.logger, level='WARNING') as captured:
            purchase = self.confirm()
        self.assertEqual(purchase['status'], 'paid')
        self.assertIn('emails_sha256', purchase['conversion']['event']['user'])
        self.assertNotIn('private@example.com', str(captured.output))
        self.assertNotIn('Customer-A', str(captured.output))

    def test_revoked_visitor_consent_prevents_enrichment_from_checkout_snapshot(self):
        self.contexts.update_one({'_id': 'ctx'}, {'$set': {'consent_context_id': 'visitor'}})
        self.contexts.update_one({'_id': 'visitor'}, {'$set': {'consent': False}}, upsert=True)
        self.assertNotIn('conversion', self.confirm())
        application.users_col.find_one.assert_not_called()
