"""Public data boundary, campaign continuity and conditional trust claims."""
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
from flask import Flask
import business_directory as directory
from public_preview import create_preview_blueprint, preview_data
from landing_search import resolve, flow_suffix
from landing_trust import trust_context, contact_statistics

with patch('threading.Thread.start'):
    import app as application


class Limits:
    def __init__(self):
        self.hits = {}

    def find_one_and_update(self, query, update, **kwargs):
        key = query['_id']
        self.hits[key] = self.hits.get(key, 0) + 1
        return {'count': self.hits[key]}


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'catalogue.sqlite3'
        self.env = patch.dict(os.environ, {'DIRECTORY_DB_PATH': str(self.path), 'REFUND_GUARANTEE_ENABLED': 'false', 'REFUND_GUARANTEE_TERMS': '', 'OFFER_DEADLINE': '', 'PREVIEW_TRUSTED_IP_HEADER': ''})
        self.env.start()
        meta = {'total': 4, 'states': [{'st': '09', 'name': 'Ciudad de México'}], 'activities': [['621211', 'Dental privado'], ['621212', 'Dental público']], 'contact_stats': {'total': 4, 'phone': {'count': 4, 'percent': 100}, 'email': {'count': 4, 'percent': 100}, 'website': {'count': 4, 'percent': 100}}}
        with sqlite3.connect(self.path) as con:
            con.executescript('''CREATE TABLE businesses (name, municipality, phone, email, website, scian, state);
                CREATE INDEX business_preview ON businesses(scian,state,municipality);
                CREATE TABLE catalogue_metadata (key PRIMARY KEY,value);
                CREATE TABLE municipalities (state,name,count);
                CREATE TABLE preview_counts (scian,state,municipality,total,phone,email,website);
                CREATE UNIQUE INDEX preview_count_key ON preview_counts(state,municipality,scian);''')
            con.execute('INSERT INTO catalogue_metadata VALUES (?,?)', ('catalogue', json.dumps(meta)))
            con.execute('INSERT INTO municipalities VALUES (?,?,?)', ('09', 'Benito Juárez', 4))
            for i in range(4):
                con.execute('INSERT INTO businesses VALUES (?,?,?,?,?,?,?)', (f'Dental {i}', 'Benito Juárez', '5512345612', 'private@example.com', 'https://private.example.com', '621211' if i < 3 else '621212', '09'))
            for code, n in [('621211', 3), ('621212', 1)]:
                for municipality in ['', 'Benito Juárez']:
                    con.execute('INSERT INTO preview_counts VALUES (?,?,?,?,?,?,?)', (code, '09', municipality, n, n, n, n))
        self.limits = Limits()
        app = Flask(__name__)
        app.register_blueprint(create_preview_blueprint(self.limits))
        self.client = app.test_client()
        preview_data.cache_clear()
        contact_statistics.cache_clear()

    def tearDown(self):
        directory._metadata.cache_clear()
        preview_data.cache_clear()
        contact_statistics.cache_clear()
        self.env.stop()
        self.temp.cleanup()

    def test_real_counts_multi_scian_and_server_masking(self):
        response = self.client.get('/api/preview?giro=dentistas&estado=ciudad-de-mexico')
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body['total'], 4)
        self.assertEqual(body['with_phone'], 4)
        self.assertEqual(len(body['results']), 3)
        for secret in ['5512345612', 'private@example.com', 'private.example.com']:
            self.assertNotIn(secret, response.get_data(as_text=True))
        self.assertEqual(set(body['results'][0]), {'name', 'municipality', 'phone', 'email', 'website'})
        self.assertEqual(body['results'][0]['phone'], '55 •••• ••12')

    def test_rate_limit_shared_and_forwarded_header_not_trusted(self):
        for _ in range(20):
            self.assertEqual(self.client.get('/api/preview?giro=dentistas&estado=09').status_code, 200)
        response = self.client.get('/api/preview?giro=dentistas&estado=09', headers={'X-Forwarded-For': 'other-ip'})
        self.assertEqual(response.status_code, 429)
        self.assertIn('Retry-After', response.headers)

    def test_invalid_filters_and_no_arbitrary_contacts_endpoint(self):
        for query in ['giro=unknown&estado=09', 'giro=dentistas&estado=99', 'giro=dentistas&estado=09&municipio=Otro', "giro=621211%27&estado=09"]:
            self.assertEqual(self.client.get('/api/preview?' + query).status_code, 400)
        first = self.client.get('/api/preview?giro=dentistas&estado=09').get_json()
        other = self.client.get('/api/preview?giro=dentistas&estado=09&page=2&ids=99').get_json()
        self.assertEqual(first, other)

    def test_public_options_do_not_contain_contacts(self):
        response = self.client.get('/api/preview/meta?estado=09')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['municipalities'], ['Benito Juárez'])
        self.assertNotIn('private', response.get_data(as_text=True))

    def test_trust_flags_and_real_stats(self):
        context = trust_context()
        self.assertFalse(context['guarantee_enabled'])
        self.assertEqual(context['offer_availability'], '')
        self.assertEqual(context['testimonials'], [])
        self.assertEqual(context['catalogue_stats']['phone']['percent'], 100)
        with patch.dict(os.environ, {'REFUND_GUARANTEE_ENABLED': 'true'}):
            self.assertFalse(trust_context()['guarantee_enabled'])
        with patch.dict(os.environ, {'REFUND_GUARANTEE_ENABLED': 'true', 'REFUND_GUARANTEE_TERMS': 'Términos aprobados', 'OFFER_DEADLINE': '2099-12-31'}):
            self.assertTrue(trust_context()['guarantee_enabled'])
            self.assertIn('31 de diciembre de 2099', trust_context()['offer_availability'])
        with patch.dict(os.environ, {'OFFER_DEADLINE': '2020-01-01'}):
            self.assertEqual(trust_context()['offer_availability'], '')

    def test_registration_from_email_recovers_paid_search(self):
        application.app.config.update(TESTING=True, SECRET_KEY='preview-test')
        search = {'giro': 'dentistas', 'estado': '09', 'municipio': 'Benito Juárez'}
        purchases = Mock()
        purchases.find_one.return_value = {'status': 'paid', 'stripe_session_id': 'paid-session', 'landing_search': search, 'email': 'ana@example.com'}
        users = Mock()
        users.find_one.return_value = None
        users.insert_one.return_value = SimpleNamespace(inserted_id='new-user')
        with patch.object(application, 'purchases_col', purchases), patch.object(application, 'users_col', users), patch.object(application, 'log_audit'), patch.object(application.stripe, 'api_key', 'test-only'):
            token = application.create_purchase_token('paid-session')
            client = application.app.test_client()
            response = client.post('/register?purchase=' + token, data={'email': 'ana@example.com', 'password': 'long-password', 'confirm_password': 'long-password'})
        self.assertEqual(response.status_code, 302)
        self.assertIn('giro=dentistas', response.location)
        self.assertIn('estado=09', response.location)
        self.assertIn('municipio=Benito', response.location)

    def test_full_click_identifiers_are_preserved(self):
        from urllib.parse import parse_qs
        value = 'long-click-id-' + 'a' * 600
        query = flow_suffix({'giro': 'dentistas', 'fbclid': value, 'utm_custom': 'valor'})
        parsed = parse_qs(query[1:])
        self.assertEqual(parsed['fbclid'], [value])
        self.assertEqual(parsed['utm_custom'], ['valor'])

    def test_webhook_purchase_persists_search(self):
        from tracking_store import Store
        from services.conversion_tracking import confirm_purchase
        search = {'giro': 'dentistas', 'estado': '09'}
        store = Store()
        purchase = confirm_purchase(store, {'id': 'paid-session', 'payment_status': 'paid', 'metadata': {'landing_search': json.dumps(search)}}, {}, 'https://example.com')
        self.assertEqual(purchase['landing_search'], search)

    def test_landing_and_checkout_keep_search_and_attribution(self):
        application.app.config.update(TESTING=True, SECRET_KEY='preview-test')
        with patch.object(application, 'tracking_contexts_col', Mock()):
            client = application.app.test_client()
            query = '?giro=dentistas&estado=ciudad-de-mexico&municipio=Benito+Ju%C3%A1rez&utm_source=meta&fbclid=click123'
            page = client.get('/' + query).get_data(as_text=True)
            self.assertIn('Todos los dentistas de Ciudad de México, con teléfono, en Excel.', page)
            self.assertIn('fbclid=click123', page)
            self.assertNotIn('Oferta por tiempo limitado', page)
            with patch.object(application.stripe, 'api_key', 'test-only'), patch.object(application.stripe.checkout.Session, 'create', return_value=SimpleNamespace(url='https://checkout.stripe.com/test')) as create:
                response = client.post('/checkout' + query, data={'name': 'Ana', 'email': 'ana@example.com', 'accept_terms': 'yes'})
            self.assertEqual(response.status_code, 303)
            args = create.call_args.kwargs
            self.assertEqual(json.loads(args['metadata']['landing_search'])['giro'], 'dentistas')
            self.assertIn('fbclid=click123', args['cancel_url'])
            self.assertEqual(args['line_items'][0]['price_data']['unit_amount'], 52000)
            with client.session_transaction() as sess:
                sess['user_id'] = 'test-user'
            app_page = client.get('/app' + query).get_data(as_text=True)
            self.assertIn('initial-directory-search', app_page)
            self.assertIn('621212', app_page)


if __name__ == '__main__':
    unittest.main()
