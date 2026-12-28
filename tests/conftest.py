import pytest
import uuid
from types import SimpleNamespace
from fastapi.testclient import TestClient

from app.main import app
from app.database import get_db
import app.main as main_module
from app.services.dedup import clear_seen_keys_cache
from app.services.pipeline import clear_fallback_image_cooldown
from app.services.public_cache import clear_public_news_cache

COLLECTION_MAPPING = {
    "NewsSource": "news_sources",
    "NewsArticle": "news_articles",
    "ReviewQueue": "review_queue",
    "PipelineRun": "pipeline_runs",
    "SchedulerLog": "scheduler_logs",
}


def _collection_name_for(model_or_name):
    name = model_or_name if isinstance(model_or_name, str) else model_or_name.__name__
    return COLLECTION_MAPPING.get(name, name.lower() + "s")


def _serialize(obj):
    if hasattr(obj, "model_dump"):
        data = obj.model_dump()
    else:
        data = {k: v for k, v in obj.__dict__.items() if not k.startswith("_")}
    data.pop("id", None)
    return data


def _hydrate(model, doc_id, data):
    data = dict(data)
    data.pop("id", None)
    if hasattr(model, "model_validate"):
        return model(id=doc_id, **data)
    return SimpleNamespace(id=doc_id, **data)


class MockDocument:
    def __init__(self, id, data, collection_data=None, collection_name=""):
        self.id = id
        self._data = data
        self._collection_data = collection_data
        self.collection_name = collection_name
        self.exists = bool(data)

    def to_dict(self):
        return self._data

    @property
    def reference(self):
        return MockDocumentReference(self.id, self._collection_data, self.collection_name)


class MockDocumentReference:
    def __init__(self, id, collection_data, collection_name=""):
        self.id = id
        self._collection_data = collection_data
        self.collection_name = collection_name

    def get(self, *args, **kwargs):
        data = self._collection_data.get(self.id, {})
        return MockDocument(self.id, data, self._collection_data, self.collection_name)

    def set(self, data):
        self._collection_data[self.id] = data

    def update(self, data):
        if self.id not in self._collection_data:
            self._collection_data[self.id] = {}
        for key, value in data.items():
            if value.__class__.__name__ == "Increment":
                current = self._collection_data[self.id].get(key, 0)
                self._collection_data[self.id][key] = current + value._value
            else:
                self._collection_data[self.id][key] = value

    def delete(self):
        self._collection_data.pop(self.id, None)


class MockQuery:
    def __init__(self, collection_data, collection_name, source_data=None):
        self._data = collection_data
        self._source_data = source_data or collection_data
        self.collection_name = collection_name

    def where(self, filter=None) -> 'MockQuery':
        if not filter:
            return self
        field = filter.field_path
        op = filter.op_string
        val = filter.value
        filtered = {}
        for k, v in self._data.items():
            if op == "==" and v.get(field) == val:
                filtered[k] = v
            elif op == "<" and v.get(field) is not None and v.get(field) < val:
                filtered[k] = v
            elif op == "in" and v.get(field) in val:
                filtered[k] = v
        return MockQuery(filtered, self.collection_name, self._source_data)

    def order_by(self, field, direction=None) -> 'MockQuery':
        reverse = "DESCENDING" in str(direction)
        if field == "__name__":
            sorted_items = sorted(
                self._data.items(),
                key=lambda item: item[0],
                reverse=reverse,
            )
        else:
            sorted_items = sorted(
                self._data.items(),
                key=lambda item: (item[1].get(field) is None, item[1].get(field)),
                reverse=reverse,
            )
        return MockQuery(dict(sorted_items), self.collection_name, self._source_data)

    def select(self, field_paths) -> 'MockQuery':
        return MockQuery(self._data, self.collection_name, self._source_data)

    def start_after(self, doc_or_values) -> 'MockQuery':
        doc_id = getattr(doc_or_values, "id", doc_or_values)
        keys = list(self._data.keys())
        if doc_id in keys:
            idx = keys.index(doc_id)
            sliced = {k: self._data[k] for k in keys[idx + 1:]}
            return MockQuery(sliced, self.collection_name, self._source_data)
        return MockQuery(self._data, self.collection_name, self._source_data)

    def limit(self, num) -> 'MockQuery':
        limited = {k: self._data[k] for k in list(self._data.keys())[:num]}
        return MockQuery(limited, self.collection_name, self._source_data)

    def stream(self):
        for k, v in self._data.items():
            yield MockDocument(k, v, self._source_data, self.collection_name)

    def get(self):
        return list(self.stream())

    def count(self) -> 'MockCountQuery':
        """Mimics Firestore aggregation .count().get()[0][0].value — costs 0 reads in mock."""
        data = self._data

        class MockCountQuery:
            def get(self):
                return [[SimpleNamespace(value=len(data))]]

        return MockCountQuery()


class MockCollection:
    def __init__(self, name, db_data):
        self.name = name
        self._db_data = db_data
        if name not in self._db_data:
            self._db_data[name] = {}

    def document(self, doc_id=None):
        if not doc_id:
            doc_id = str(uuid.uuid4())
        return MockDocumentReference(doc_id, self._db_data[self.name], self.name)

    def where(self, filter=None) -> MockQuery:
        return MockQuery(self._db_data[self.name], self.name).where(filter)

    def order_by(self, field, direction=None) -> MockQuery:
        return MockQuery(self._db_data[self.name], self.name).order_by(field, direction)

    def select(self, field_paths) -> MockQuery:
        return MockQuery(self._db_data[self.name], self.name).select(field_paths)

    def limit(self, num) -> MockQuery:
        return MockQuery(self._db_data[self.name], self.name).limit(num)

    def stream(self):
        return MockQuery(self._db_data[self.name], self.name).stream()

    def get(self):
        return MockQuery(self._db_data[self.name], self.name).get()

    def count(self):
        collection = self

        class CountQuery:
            def get(self):
                return [[SimpleNamespace(value=len(collection._db_data[collection.name]))]]

        return CountQuery()


class MockWriteBatch:
    def __init__(self):
        self._ops = []

    def set(self, ref, data):
        self._ops.append(("set", ref, data))

    def update(self, ref, data):
        self._ops.append(("update", ref, data))

    def delete(self, ref):
        self._ops.append(("delete", ref, None))

    def commit(self):
        for op, ref, data in self._ops:
            if op == "set":
                ref.set(data)
            elif op == "update":
                ref.update(data)
            elif op == "delete":
                ref.delete()
        self._ops.clear()


class DualMock:
    def __init__(self):
        self._data = {}
        self._tracked = []

    # --- FIRESTORE INTERFACE ---
    def collection(self, name):
        return MockCollection(name, self._data)

    def get_all(self, references, field_paths=None, transaction=None):
        for ref in references:
            yield ref.get()

    def batch(self):
        return MockWriteBatch()

    def transaction(self):
        return self

    # --- SQLALCHEMY MOCK INTERFACE (used by tests only) ---
    def add(self, obj):
        cls_name = obj.__class__.__name__
        col_name = _collection_name_for(cls_name)

        if not getattr(obj, "id", None):
            obj.id = str(uuid.uuid4())

        data = _serialize(obj)

        self.collection(col_name).document(obj.id).set(data)
        if obj not in self._tracked:
            self._tracked.append(obj)

    def add_all(self, objs):
        for o in objs:
            self.add(o)

    def flush(self):
        pass

    def commit(self):
        for obj in list(self._tracked):
            self.add(obj)

    def rollback(self):
        pass

    def close(self):
        pass

    def refresh(self, obj):
        cls_name = obj.__class__.__name__
        col_name = _collection_name_for(cls_name)

        data = self.collection(col_name).document(obj.id).get().to_dict()
        if data:
            for k, v in data.items():
                setattr(obj, k, v)

    def get(self, model, obj_id):
        col_name = _collection_name_for(model)
        data = self.collection(col_name).document(obj_id).get().to_dict()
        if not data:
            return None
        return _hydrate(model, obj_id, data)

    def query(self, model):
        col_name = _collection_name_for(model)

        class Q:
            def __init__(self, parent):
                self.parent = parent
                self.col = parent.collection(col_name)
                self._items = dict(self.col._db_data[col_name])

            def count(self):
                return len(self._items)

            def filter(self, *args, **kwargs):
                return self

            def filter_by(self, *args, **kwargs):
                self._items = {
                    k: v
                    for k, v in self._items.items()
                    if all(v.get(field) == value for field, value in kwargs.items())
                }
                return self

            def first(self):
                for doc_id, data in self._items.items():
                    return _hydrate(model, doc_id, data)
                return None

            def all(self):
                return [_hydrate(model, doc_id, data) for doc_id, data in self._items.items()]

            def delete(self):
                deleted = 0
                for doc_id in list(self._items):
                    if doc_id in self.col._db_data[col_name]:
                        del self.col._db_data[col_name][doc_id]
                        deleted += 1
                return deleted

        return Q(self)


@pytest.fixture(autouse=True)
def _reset_pipeline_caches():
    clear_seen_keys_cache()
    clear_fallback_image_cooldown()
    yield
    clear_seen_keys_cache()
    clear_fallback_image_cooldown()


@pytest.fixture
def db():
    clear_seen_keys_cache()
    clear_fallback_image_cooldown()
    return DualMock()

@pytest.fixture
def client(db, monkeypatch):
    from app.config import settings
    clear_public_news_cache()
    clear_seen_keys_cache()
    clear_fallback_image_cooldown()
    monkeypatch.setattr(settings, "api_key", "")
    monkeypatch.setattr(settings, "admin_auth_required", False)
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(main_module, "get_firestore_client", lambda: db)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()
    clear_public_news_cache()
    clear_seen_keys_cache()
    clear_fallback_image_cooldown()
