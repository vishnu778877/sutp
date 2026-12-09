import os
import sys

os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://automate:automate@localhost:55433/automate_test")
os.environ["ENVIRONMENT"] = "test"
os.environ["ALLOW_MOCK_INTEGRATIONS"] = "true"
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402
from app import models  # noqa: E402,F401
from app.db import Base, SessionLocal, engine, session_scope  # noqa: E402
from app.services.documents import LocalStorage, set_storage  # noqa: E402
from app.services.truckstop import service as ts_service  # noqa: E402
from app.services.truckstop.mock import MockTruckstopClient  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _schema(tmp_path_factory):
    e = engine()
    Base.metadata.drop_all(e)
    Base.metadata.create_all(e)
    set_storage(LocalStorage(str(tmp_path_factory.mktemp("att"))))
    yield


@pytest.fixture(autouse=True)
def _approving_reviewer():
    """The AI review agent never calls a real model in tests: by default it approves. Reviewer tests replace it."""
    from app.services import orchestrator as orch
    from .helpers import FakeLLM
    real = orch.review_llm
    orch.review_llm = lambda db, org_id: (FakeLLM(), None)
    yield
    orch.review_llm = real


@pytest.fixture(autouse=True)
def _clean():
    with engine().begin() as c:
        c.execute(text("TRUNCATE organizations, users CASCADE"))
        c.execute(text("TRUNCATE background_jobs"))
    ts_service.set_client_factory(None)
    yield
    ts_service.set_client_factory(None)


@pytest.fixture
def org():
    from app.models import ConnectedEmailAccount, Organization
    with session_scope() as db:
        o = Organization(name="Acme Brokers")
        db.add(o)
        db.flush()
        a = ConnectedEmailAccount(org_id=o.id, email="ops@acme.test", refresh_token_enc="x")
        db.add(a)
        db.flush()
        ids = {"org_id": o.id, "account_id": a.id}
    return ids


@pytest.fixture
def mock_ts():
    m = MockTruckstopClient()
    ts_service.set_client_factory(lambda org_id: m)
    return m
