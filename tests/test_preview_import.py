"""Build real SQLite aggregates from compressed source fixtures."""
import gzip
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from scripts import import_directory


class PreviewImportTests(unittest.TestCase):
    def test_build_computes_counts_and_index_for_preview(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            assets = root / 'directory_data'
            assets.mkdir()
            target = root / 'catalogue.sqlite3'
            meta = {'total': 3, 'edition': 'test', 'states': [{'st': '09', 'name': 'Ciudad de México', 'n': 3}], 'sect': ['Salud'], 'scian': [['621211', 'Dental privado']], 'rang': ['0 a 5'], 'alta': ['test']}
            (assets / 'metadata.json').write_text(json.dumps(meta))
            lines = []
            for i, contacts in enumerate([('5512345612', '', ''), ('', 'private@example.com', 'private.example.com'), ('', '', '')]):
                lines.append('\t'.join(['0,0,0,5,0,0,19,-99,03000,0', 'Legal', f'Dental {i}', *contacts, 'Dirección']))
            with gzip.open(assets / '09.json.gz', 'wt') as out:
                json.dump({'mun': ['Benito Juárez'], 'rows': '\n'.join(lines)}, out)
            with patch.object(import_directory, 'ROOT', root), patch.dict(os.environ, {'DIRECTORY_DB_PATH': str(target)}):
                import_directory.build()
            with sqlite3.connect(target) as con:
                self.assertEqual(con.execute("SELECT total,phone,email,website FROM preview_counts WHERE municipality='' ").fetchone(), (3, 1, 1, 1))
                self.assertEqual(con.execute("SELECT total,phone,email,website FROM preview_counts WHERE municipality='Benito Juárez'").fetchone(), (3, 1, 1, 1))
                stored = json.loads(con.execute("SELECT value FROM catalogue_metadata WHERE key='catalogue'").fetchone()[0])
                self.assertEqual(stored['contact_stats']['phone']['percent'], 33.3)
                self.assertEqual([r[2] for r in con.execute('PRAGMA index_info(business_preview)')], ['scian', 'state', 'municipality'])
                self.assertEqual(con.execute('PRAGMA user_version').fetchone()[0], 2)
