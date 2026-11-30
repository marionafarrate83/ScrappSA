"""Small locked Mongo test double for atomic outbox transitions (not a database emulator)."""
import copy
import threading
from types import SimpleNamespace


def read(doc, path):
    for key in path.split('.'):
        if not isinstance(doc, dict) or key not in doc:
            return None
        doc = doc[key]
    return doc


def write(doc, path, value):
    keys = path.split('.')
    for key in keys[:-1]:
        doc = doc.setdefault(key, {})
    doc[keys[-1]] = copy.deepcopy(value)


def matches(doc, query):
    for key, value in query.items():
        actual = read(doc, key)
        if isinstance(value, dict):
            for op, operand in value.items():
                if op == '$exists' and (actual is not None) != operand:
                    return False
                if op == '$in' and actual not in operand:
                    return False
                if op == '$lte' and (actual is None or actual > operand):
                    return False
                if op == '$lt' and (actual is None or actual >= operand):
                    return False
                if op == '$gte' and (actual is None or actual < operand):
                    return False
        elif actual != value:
            return False
    return True


class Store:
    def __init__(self):
        self.docs = []
        self.lock = threading.RLock()

    def create_index(self, *args, **kwargs):
        pass

    def find_one(self, query):
        with self.lock:
            return copy.deepcopy(next((d for d in self.docs if matches(d, query)), None))

    def update_one(self, query, update, upsert=False):
        with self.lock:
            doc = next((d for d in self.docs if matches(d, query)), None)
            new = doc is None
            if new:
                if not upsert:
                    return
                doc = dict(query)
                doc.setdefault('_id', str(len(self.docs) + 1))
                self.docs.append(doc)
            if new:
                for key, value in update.get('$setOnInsert', {}).items():
                    write(doc, key, value)
            for key, value in update.get('$set', {}).items():
                write(doc, key, value)
            for key, value in update.get('$inc', {}).items():
                write(doc, key, (read(doc, key) or 0) + value)
            return SimpleNamespace(matched_count=0 if new else 1)

    def find_one_and_update(self, query, update, **kwargs):
        with self.lock:
            doc = self.find_one(query)
            if doc is None:
                return None
            self.update_one({'_id': doc['_id']}, update)
            return self.find_one({'_id': doc['_id']})
