import pytest
import uuid
from fastapi.testclient import TestClient

from app.main import app
from app.database import get_db

class MockDocument:
    def __init__(self, id, data):
        self.id = id
        self._data = data
        self.exists = bool(data)

    def to_dict(self):
        return self._data
        
    @property
    def reference(self):
        return MockDocumentReference(self.id, self._data, self.collection_name)
        
class MockDocumentReference:
    def __init__(self, id, collection_data, collection_name=""):
        self.id = id
        self._collection_data = collection_data
        self.collection_name = collection_name

    def get(self):
        data = self._collection_data.get(self.id, {})
        m = MockDocument(self.id, data)
        m.collection_name = self.collection_name
        return m

    def set(self, data):
        self._collection_data[self.id] = data

    def update(self, data):
        if self.id not in self._collection_data:
            self._collection_data[self.id] = {}
        self._collection_data[self.id].update(data)

    def delete(self):
        self._collection_data.pop(self.id, None)


class MockQuery:
    def __init__(self, collection_data, collection_name):
        self._data = collection_data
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
        return MockQuery(filtered, self.collection_name)

    def order_by(self, field, direction=None) -> 'MockQuery':
        return self

    def limit(self, num) -> 'MockQuery':
        limited = {k: self._data[k] for k in list(self._data.keys())[:num]}
        return MockQuery(limited, self.collection_name)

    def stream(self):
        for k, v in self._data.items():
            m = MockDocument(k, v)
            m.collection_name = self.collection_name
            yield m

    def get(self):
        return list(self.stream())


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
        return MockQuery(self._db_data[self.name], self.name)

    def limit(self, num) -> MockQuery:
        return MockQuery(self._db_data[self.name], self.name).limit(num)

    def stream(self):
        return MockQuery(self._db_data[self.name], self.name).stream()
        
    def get(self):
        return MockQuery(self._db_data[self.name], self.name).get()

class DualMock:
    def __init__(self):
        self._data = {}
        
    # --- FIRESTORE INTERFACE ---
    def collection(self, name):
        return MockCollection(name, self._data)
        
    def transaction(self):
        return self
        
    # --- SQLALCHEMY MOCK INTERFACE (used by tests only) ---
    def add(self, obj):
        cls_name = obj.__class__.__name__
        collection_mapping = {
            "NewsSource": "news_sources",
            "NewsArticle": "news_articles",
            "ReviewQueue": "review_queue",
            "PipelineRun": "pipeline_runs",
            "SchedulerLog": "scheduler_logs"
        }
        col_name = collection_mapping.get(cls_name, cls_name.lower() + "s")
        
        if not getattr(obj, "id", None):
            obj.id = str(uuid.uuid4())
            
        data = {}
        if hasattr(obj, "model_dump"):
            data = obj.model_dump()
        else:
            data = {k: v for k, v in obj.__dict__.items() if not k.startswith("_")}
            
        self.collection(col_name).document(obj.id).set(data)
        
    def add_all(self, objs):
        for o in objs:
            self.add(o)
            
    def flush(self):
        pass
        
    def commit(self):
        pass
        
    def refresh(self, obj):
        cls_name = obj.__class__.__name__
        collection_mapping = {
            "NewsSource": "news_sources",
            "NewsArticle": "news_articles",
            "ReviewQueue": "review_queue",
            "PipelineRun": "pipeline_runs",
            "SchedulerLog": "scheduler_logs"
        }
        col_name = collection_mapping.get(cls_name, cls_name.lower() + "s")
        
        data = self.collection(col_name).document(obj.id).get().to_dict()
        if data:
            for k, v in data.items():
                setattr(obj, k, v)
                
    def query(self, model):
        # For tests that do db.query(Model).count()
        cls_name = model.__name__
        collection_mapping = {
            "NewsSource": "news_sources",
            "NewsArticle": "news_articles",
            "ReviewQueue": "review_queue",
            "PipelineRun": "pipeline_runs",
            "SchedulerLog": "scheduler_logs"
        }
        col_name = collection_mapping.get(cls_name, cls_name.lower() + "s")
        
        class Q:
            def __init__(self, parent):
                self.col = parent.collection(col_name)
            def count(self):
                return len(self.col._db_data[col_name])
            def filter(self, *args, **kwargs):
                return self
            def filter_by(self, *args, **kwargs):
                return self
            def first(self):
                res = list(self.col._db_data[col_name].values())
                return res[0] if res else None
            def all(self):
                return list(self.col._db_data[col_name].values())
                
        return Q(self)

@pytest.fixture
def db():
    return DualMock()

@pytest.fixture(scope="module")
def client():
    mock_db = DualMock()
    app.dependency_overrides[get_db] = lambda: mock_db
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()
