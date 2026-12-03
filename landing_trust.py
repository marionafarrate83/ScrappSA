"""Owner-confirmed commercial statements; disabled until configured."""
import sqlite3
import json
import os
from datetime import date, datetime
from zoneinfo import ZoneInfo
from landing_search import ROOT
from business_directory import metadata
from functools import lru_cache


@lru_cache(maxsize=1)
def contact_statistics(version):
    try:
        return metadata().get('contact_stats')
    except (OSError, ValueError, sqlite3.Error):
        return None


def trust_context():
    deadline = None
    try:
        deadline = date.fromisoformat(os.getenv('OFFER_DEADLINE', ''))
    except ValueError:
        pass
    months = ('enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre').split()
    availability = ''
    if deadline and deadline >= datetime.now(ZoneInfo('America/Mexico_City')).date():
        availability = f'Precio de lanzamiento hasta el {deadline.day} de {months[deadline.month-1]} de {deadline.year}'
    terms = os.getenv('REFUND_GUARANTEE_TERMS', '').strip()
    # One metadata read per catalogue version; never scan contacts on a request.
    from business_directory import database_path
    try:
        version = (str(database_path()), database_path().stat().st_mtime_ns)
    except OSError:
        version = None
    stats = contact_statistics(version) if version else None
    return {'offer_availability': availability,
            'guarantee_enabled': os.getenv('REFUND_GUARANTEE_ENABLED', 'false').lower() == 'true' and bool(terms),
            'guarantee_terms': terms,
            'data_source': os.getenv('DIRECTORY_SOURCE_LABEL', '').strip() or 'TODO: Mario confirma la fuente exacta del catálogo (fuente declarada: DENUE / INEGI).',
            'catalogue_stats': stats,
            'testimonials': json.loads((ROOT / 'config/testimonials.json').read_text())}
