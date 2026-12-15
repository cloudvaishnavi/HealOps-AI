from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from pymongo.errors import ConnectionFailure, DuplicateKeyError

from backend.app.core.config import Settings
from backend.app.main import create_app

SIGNING_SECRET = "test-signing-key-" * 3
ADMIN_PASSWORD = "local unit test password"


class Cursor:
    def __init__(self, records):
        self.records = list(records)

    def sort(self, field, ascending=1):
        if isinstance(field, list):
            for key, direction in reversed(field):
                self.records.sort(
                    key=lambda record: (record.get(key) is None, record.get(key) if record.get(key) is not None else ""),
                    reverse=(direction == -1),
                )
        else:
            self.records.sort(
                key=lambda record: (record.get(field) is None, record.get(field) if record.get(field) is not None else ""),
                reverse=(ascending == -1),
            )
        return self

    def skip(self, count):
        self.records = self.records[count:]
        return self

    def limit(self, count):
        self.records = self.records[:count]
        return self

    async def to_list(self, length=None):
        items = self.records[:length] if length is not None else self.records
        return [item.copy() for item in items]

    async def __aiter__(self):
        for record in self.records:
            yield record.copy()


def matches(record, filters):
    for key, expected in filters.items():
        if key == "$and":
            if not all(matches(record, item) for item in expected):
                return False
            continue
        if key == "$or":
            if not any(matches(record, item) for item in expected):
                return False
            continue
        value = record.get(key)
        if isinstance(expected, dict):
            for op, target in expected.items():
                if op == "$gt":
                    if value is None or value <= target:
                        return False
                elif op == "$gte":
                    if value is None or value < target:
                        return False
                elif op == "$lt":
                    if value is None or value >= target:
                        return False
                elif op == "$lte":
                    if value is None or value > target:
                        return False
                elif op == "$ne":
                    if value == target:
                        return False
                elif op == "$in":
                    if value not in target:
                        return False
                elif op == "$exists":
                    present = key in record
                    if bool(target) != present:
                        return False
                else:
                    raise AssertionError(f"Unsupported test operator {op}")
        elif value != expected:
            return False
    return True


def apply_updates(item, updates):
    if "$set" in updates:
        item.update(updates["$set"])
    for key in updates.get("$unset", {}):
        item.pop(key, None)
    for key, value in updates.get("$max", {}).items():
        if key not in item or item[key] < value:
            item[key] = value
    for key, value in updates.get("$inc", {}).items():
        item[key] = item.get(key, 0) + value
    for key, value in updates.get("$addToSet", {}).items():
        lst = list(item.get(key, []))
        if value not in lst:
            lst.append(value)
        item[key] = lst


class Collection:
    def __init__(self):
        self.records = []
        self.indexes = []

    async def create_indexes(self, indexes):
        self.indexes = [item.document for item in indexes]

    def _check_unique(self, candidate, *, ignore_index=None):
        for index in self.indexes:
            if not index.get("unique"):
                continue
            partial = index.get("partialFilterExpression")
            if partial and not matches(candidate, partial):
                continue
            keys = list(index["key"].keys())
            if index.get("sparse") and all(k not in candidate for k in keys):
                continue
            if not all(k in candidate for k in keys):
                continue
            for idx, existing in enumerate(self.records):
                if idx == ignore_index:
                    continue
                if partial and not matches(existing, partial):
                    continue
                if all(existing.get(k) == candidate.get(k) for k in keys):
                    raise DuplicateKeyError("test duplicate")

    async def insert_one(self, record):
        candidate = record.copy()
        candidate.setdefault("_id", uuid4().hex)
        self._check_unique(candidate)
        self.records.append(candidate)

    async def find_one(self, filters, projection=None):
        found = next((item.copy() for item in self.records if matches(item, filters)), None)
        return found

    def find(self, filters=None):
        return Cursor([item for item in self.records if matches(item, filters or {})])

    async def count_documents(self, filters):
        return sum(1 for item in self.records if matches(item, filters))

    async def update_one(self, filters, updates, *, upsert=False):
        for idx, item in enumerate(self.records):
            if matches(item, filters):
                candidate = item.copy()
                apply_updates(candidate, updates)
                self._check_unique(candidate, ignore_index=idx)
                self.records[idx] = candidate
                return SimpleNamespace(matched_count=1, modified_count=1, upserted_id=None)
        if upsert:
            candidate = {k: v for k, v in filters.items() if not k.startswith("$") and not isinstance(v, dict)}
            if "$setOnInsert" in updates:
                candidate.update(updates["$setOnInsert"])
            apply_updates(candidate, updates)
            candidate.setdefault("_id", uuid4().hex)
            self._check_unique(candidate)
            self.records.append(candidate)
            return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=candidate.get("_id"))
        return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=None)

    async def update_many(self, filters, updates):
        modified = 0
        for idx, item in enumerate(self.records):
            if matches(item, filters):
                candidate = item.copy()
                apply_updates(candidate, updates)
                self._check_unique(candidate, ignore_index=idx)
                self.records[idx] = candidate
                modified += 1
        return SimpleNamespace(matched_count=modified, modified_count=modified)

    async def find_one_and_update(self, filters, updates, *, return_document=True, upsert=False):
        for idx, item in enumerate(self.records):
            if matches(item, filters):
                before = item.copy()
                candidate = item.copy()
                apply_updates(candidate, updates)
                self._check_unique(candidate, ignore_index=idx)
                self.records[idx] = candidate
                return candidate.copy() if return_document else before
        if upsert:
            candidate = {k: v for k, v in filters.items() if not k.startswith("$") and not isinstance(v, dict)}
            if "$setOnInsert" in updates:
                candidate.update(updates["$setOnInsert"])
            apply_updates(candidate, updates)
            candidate.setdefault("_id", uuid4().hex)
            self._check_unique(candidate)
            self.records.append(candidate)
            return candidate.copy() if return_document else None
        return None

    async def replace_one(self, filters, record):
        for index, item in enumerate(self.records):
            if matches(item, filters):
                candidate = record.copy()
                self._check_unique(candidate, ignore_index=index)
                self.records[index] = candidate
                return SimpleNamespace(matched_count=1)
        return SimpleNamespace(matched_count=0)

    async def delete_one(self, filters):
        for index, item in enumerate(self.records):
            if matches(item, filters):
                self.records.pop(index)
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)

    async def delete_many(self, filters):
        before = len(self.records)
        self.records = [item for item in self.records if not matches(item, filters)]
        return SimpleNamespace(deleted_count=before - len(self.records))


class MongoDatabase:
    def __init__(self, client):
        self.client = client
        self.users = Collection()
        self.applications = Collection()
        self.agents = Collection()
        self.telemetry = Collection()
        self.incidents = Collection()
        self.diagnosis_state = Collection()
        self.recovery_policies = Collection()
        self.recovery_jobs = Collection()
        self.recovery_attempts = Collection()
        self.approvals = Collection()
        self.recovery_verifications = Collection()
        self.emergency_stops = Collection()
        self.audit_events = Collection()
        self.configuration_versions = Collection()
        self.alerts = Collection()

    async def command(self, name):
        assert name == "ping"
        if self.client.fail_ping:
            raise ConnectionFailure("sensitive test connection failure")
        return {"ok": 1}


class MongoClient:
    def __init__(self):
        self.databases = {}
        self.fail_ping = False
        self.closed = False

    def __getitem__(self, name):
        if name not in self.databases:
            self.databases[name] = MongoDatabase(self)
        return self.databases[name]

    async def close(self):
        self.closed = True


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def config():
    return Settings(
        _env_file=None, mongodb_uri="mongodb+srv://user:unused@placeholder.mongodb.net",
        jwt_secret=SIGNING_SECRET, bootstrap_username="admin", bootstrap_password=ADMIN_PASSWORD,
    )


@pytest.fixture
def mongo_client(monkeypatch):
    client = MongoClient()
    monkeypatch.setattr("backend.app.database.mongo.AsyncMongoClient", lambda *args, **kwargs: client)
    return client


@pytest.fixture
async def api(config, mongo_client):
    app = create_app(config)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            yield client
