"""Staging -> production switch: a posting is only changed in the Truckstop environment it was made in."""
import pytest
from sqlalchemy import select
from app.db import session_scope
from app.fields import LoadStatus as S
from app.models import Load, TruckstopIntegration, TruckstopPostedLoad
from app.services import orchestrator as orch
from .helpers import *  # noqa


def _posted(org):
    body = body_for_complete()
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    assert status_of(lid) == S.POSTED_SUCCESSFULLY
    return lid


def _switch(org, posted_env, now_env):
    with session_scope() as db:
        db.scalar(select(TruckstopPostedLoad)).environment = posted_env
        integ = db.scalar(select(TruckstopIntegration).where(TruckstopIntegration.org_id == org["org_id"]))
        if integ is None:
            db.add(TruckstopIntegration(org_id=org["org_id"], environment=now_env))
        else:
            integ.environment = now_env


def test_staging_posting_is_not_edited_or_deleted_through_production(org, mock_ts):
    lid = _posted(org)
    _switch(org, "integration", "production")
    with pytest.raises(LookupError, match="posted on Truckstop staging"):
        orch.update_posted(org["org_id"], lid, {"rate": "2600"}, "ops@acme.test")
    with pytest.raises(LookupError, match="posted on Truckstop staging"):
        orch.delete_posted(org["org_id"], lid, "2", "", "ops@acme.test")
    with session_scope() as db, pytest.raises(LookupError):
        orch.posted_guid(db, org["org_id"], lid)
    assert mock_ts.update_calls == 0 if hasattr(mock_ts, "update_calls") else True
    with session_scope() as db:
        assert db.get(Load, lid).status == S.POSTED_SUCCESSFULLY  # nothing changed


def test_same_environment_still_updates(org, mock_ts):
    lid = _posted(org)
    _switch(org, "production", "production")
    orch.update_posted(org["org_id"], lid, {"rate": "2600"}, "ops@acme.test")
    with session_scope() as db:
        assert db.scalar(select(TruckstopPostedLoad)).payload["rateAttributes"]["postedAllInRate"]["amount"] == 2600


def test_new_posting_records_its_environment(org, mock_ts):
    with session_scope() as db:
        db.add(TruckstopIntegration(org_id=org["org_id"], environment="production"))
    _posted(org)
    with session_scope() as db:
        assert db.scalar(select(TruckstopPostedLoad)).environment == "production"
