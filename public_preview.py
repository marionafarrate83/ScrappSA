"""Fixed, non-paginated preview. Raw contacts never cross the API boundary."""
from contextlib import closing
from functools import lru_cache
import hashlib
import ipaddress
import os
import sqlite3
import time
from datetime import datetime, timedelta
from flask import Blueprint, jsonify, request
from pymongo import ReturnDocument
from business_directory import connect, database_path, metadata
from landing_search import GIROS, resolve


def masked(value, kind):
    value = value.strip()
    if not value:
        return None
    if kind == 'phone':
        digits = ''.join(c for c in value if c.isdigit())
        return digits[:2] + ' •••• ••' + digits[-2:] if len(digits) >= 8 else '••••••'
    return '••••@••••.•••' if kind == 'email' else 'www.••••••.•••'


@lru_cache(maxsize=1024)
def preview_data(version, giro, state, municipality):
    context = resolve({'giro': giro, 'estado': state, 'municipio': municipality})
    codes = context['codes']
    placeholders = ','.join('?' for _ in codes)
    with closing(connect()) as con:
        counts = con.execute(f'SELECT COALESCE(SUM(total),0), COALESCE(SUM(phone),0), COALESCE(SUM(email),0), COALESCE(SUM(website),0) FROM preview_counts WHERE state=? AND municipality=? AND scian IN ({placeholders})', [state, municipality, *codes]).fetchone()
        rows = []
        for code in codes:
            query = 'SELECT name, municipality, phone, email, website FROM businesses WHERE scian=? AND state=?'
            values = [code, state]
            if municipality:
                query += ' AND municipality=?'
                values.append(municipality)
            rows.extend(con.execute(query + ' LIMIT ?', [*values, 3-len(rows)]).fetchall())
            if len(rows) == 3:
                break
    return {'total': counts[0], 'with_phone': counts[1], 'with_email': counts[2], 'with_website': counts[3],
            'giro': context['label'], 'state_name': context['state_name'],
            'results': [{'name': r['name'], 'municipality': r['municipality'],
                         **{k: masked(r[k], k) for k in ('phone', 'email', 'website')}} for r in rows]}


def create_preview_blueprint(limits):
    bp = Blueprint('public_preview', __name__)

    @bp.before_request
    def limit():
        # Railway's HTTP edge supplies X-Real-IP. Other deployments use the
        # socket unless an operator explicitly configures a trusted header.
        header = os.getenv('PREVIEW_TRUSTED_IP_HEADER', 'X-Real-IP' if os.getenv('RAILWAY_ENVIRONMENT_ID') else '')
        ip = request.headers.get(header, '') if header else request.remote_addr
        try:
            ip = str(ipaddress.ip_address(ip or ''))
        except ValueError:
            ip = request.remote_addr
        key = hashlib.sha256((ip or 'unknown').encode()).hexdigest()
        bucket = int(time.time()) // 600
        try:
            doc = limits.find_one_and_update({'_id': f'{request.endpoint}:{key}:{bucket}'},
                {'$inc': {'count': 1}, '$setOnInsert': {'expires_at': datetime.utcnow() + timedelta(minutes=20)}}, upsert=True, return_document=ReturnDocument.AFTER)
            if doc['count'] > 20:
                return jsonify(error='Has alcanzado el límite. Intenta de nuevo en unos minutos.'), 429, {'Retry-After': str(600-int(time.time()) % 600)}
        except Exception:
            return jsonify(error='La búsqueda de prueba no está disponible. Intenta más tarde.'), 503

    @bp.errorhandler(ValueError)
    def invalid(error):
        return jsonify(error=str(error)), 400

    @bp.errorhandler(OSError)
    @bp.errorhandler(sqlite3.Error)
    def unavailable(error):
        return jsonify(error='Catálogo temporalmente no disponible. Intenta más tarde.'), 503

    @bp.get('/api/preview/meta')
    def options():
        meta = metadata()
        state = request.args.get('estado', '')[:2]
        with closing(connect()) as con:
            municipalities = [r[0] for r in con.execute('SELECT name FROM municipalities WHERE state=? ORDER BY name', (state,))] if state else []
        return jsonify(states=[{'st': s['st'], 'name': s['name']} for s in meta['states']],
                       giros=[{'value': k, 'label': v['label']} for k, v in GIROS.items() if all(c in dict(meta['activities']) for c in v['scian'])] + [{'value': c, 'label': n} for c, n in meta['activities']], municipalities=municipalities)

    @bp.get('/api/preview')
    def preview():
        context = resolve(request.args)
        return jsonify(preview_data((str(database_path()), database_path().stat().st_mtime_ns), context['giro'], context['estado'], context['municipio']))

    return bp
