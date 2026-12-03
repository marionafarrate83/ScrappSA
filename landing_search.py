"""Shared public campaign vocabulary and validated search context."""
import json
import re
import unicodedata
from pathlib import Path
from urllib.parse import urlencode
from business_directory import metadata, connect
from contextlib import closing

ROOT = Path(__file__).resolve().parent
GIROS = json.loads((ROOT / 'config/landing_giros.json').read_text())


def slug(value):
    text = ''.join(c for c in unicodedata.normalize('NFD', str(value).lower()) if not unicodedata.combining(c))
    return re.sub(r'[^a-z0-9]+', '-', text).strip('-')


def resolve(args):
    giro = args.get('giro', '').strip()[:160]
    state = args.get('estado', '').strip()[:160]
    municipality = args.get('municipio', '').strip()[:160]
    meta = metadata()
    activities = dict(meta['activities'])
    if giro in GIROS:
        codes = GIROS[giro]['scian']
        label = GIROS[giro]['label']
    elif giro in activities:
        codes, label = [giro], activities[giro]
    else:
        raise ValueError('Selecciona un giro válido.')
    if any(code not in activities for code in codes):
        raise ValueError('El giro no está disponible en este catálogo.')
    selected = next((s for s in meta['states'] if state == s['st'] or slug(state) == slug(s['name'])), None)
    if not selected:
        raise ValueError('Selecciona un estado válido.')
    if municipality:
        with closing(connect()) as con:
            if not con.execute('SELECT 1 FROM municipalities WHERE state=? AND name=?', (selected['st'], municipality)).fetchone():
                raise ValueError('Selecciona un municipio válido para ese estado.')
    return {'giro': giro, 'estado': selected['st'], 'municipio': municipality,
            'codes': codes, 'label': label, 'state_name': selected['name']}


def search_params(context):
    return {key: context[key] for key in ('giro', 'estado', 'municipio') if context.get(key)}


def flow_suffix(args):
    kept = [(k, v) for k, v in args.items() if (k.startswith('utm_') and re.fullmatch(r'utm_[a-zA-Z0-9_]{1,50}', k)) or k in ('fbclid', 'giro', 'estado', 'municipio')]
    return '?' + urlencode(kept) if kept else ''
