"""MOCK Truckstop adapter. Used only by automated tests and the explicit `mock` environment
(blocked unless ALLOW_MOCK_INTEGRATIONS=true). Nothing here ever talks to Truckstop.

Behaviours are scripted per call so tests can exercise: success, invalid payload, auth failure, rate limit,
temporary server error, timeout (with or without the load actually being created), uncertain outcome."""
import uuid
from collections import deque
from .client import (ApiResult, TruckstopAuthError, TruckstopRejected, TruckstopRetryable, TruckstopUncertain)


class MockTruckstopClient:
    is_mock = True

    def __init__(self, script: list[str] | None = None):
        # script entries consumed one per create_load call: ok | invalid | auth | rate_limit | server_error |
        # timeout_not_created | timeout_created | unavailable
        self.script = deque(script or [])
        self.loads: dict[str, dict] = {}
        self.create_calls = 0
        self.search_calls = 0
        self.deleted: list[str] = []
        self.delete_reasons: list[str] = []
        self.updates: list[tuple[str, dict]] = []
        self.search_fail = False

    def _create(self, payload):
        guid = str(uuid.uuid4())
        self.loads[guid] = {**payload, "loadId": guid}
        return guid

    def create_load(self, payload: dict, load_id=None) -> ApiResult:
        self.create_calls += 1
        step = self.script.popleft() if self.script else "ok"
        if step == "ok":
            guid = self._create(payload)
            return ApiResult(201, {"loadId": guid, "loadState": {"loadStateId": 1, "loadStateDescription": "Posted"},
                                   "loadNumber": payload.get("loadNumber")}, {"Location": f"/loadmanagement/v2/load/{guid}"},
                             "mock-corr")
        if step == "invalid_location":  # Truckstop's answer for a town it does not know (code 50)
            loc = payload["loadStops"][-1]["location"]
            where = f"{loc.get('city')}, {loc.get('state')}, {loc.get('countryCode')}"
            raise TruckstopRejected("HTTP 400: invalid location", status=400, body={
                "errors": {"LoadStops": ["50", f"The location {where} is invalid.", "InvalidLocation"]},
                "statusSet": [{"code": 50, "field": "LoadStops", "message": f"The location {where} is invalid."}]})
        if step == "invalid":
            raise TruckstopRejected("HTTP 400: invalid payload", status=400, body={"errors": ["mock invalid"]})
        if step == "auth":
            raise TruckstopAuthError("authorization failed (401)", status=401)
        if step == "rate_limit":
            raise TruckstopRetryable("HTTP 429", status=429)
        if step == "unavailable":
            raise TruckstopRetryable("HTTP 503", status=503)
        if step == "server_error":
            raise TruckstopUncertain("HTTP 500: outcome unknown", status=500)
        if step == "timeout_not_created":
            raise TruckstopUncertain("read timeout")
        if step == "timeout_created":
            self._create(payload)  # server processed it, but the client never saw the response
            raise TruckstopUncertain("read timeout")
        raise AssertionError(step)

    def find_load_by_number(self, load_number: str, *, pages: int = 3):
        self.search_calls += 1
        if self.search_fail:
            raise TruckstopUncertain("search unavailable")
        for v in self.loads.values():
            if v.get("loadNumber") == load_number:
                return v
        return None

    def get_load(self, guid):
        if guid not in self.loads:
            raise TruckstopRejected("HTTP 404", status=404)
        return ApiResult(200, self.loads[guid])

    def update_load(self, guid, body):
        if guid not in self.loads:
            raise TruckstopRejected("HTTP 404", status=404)
        self.updates.append((guid, body))
        self.loads[guid] = {**body, "loadId": guid}
        return ApiResult(201, {**body, "loadId": guid, "loadState": {"loadStateId": 1, "loadStateDescription": "Posted"}})

    def delete_load(self, guid, reason, comment=""):
        self.loads.pop(guid, None)
        self.deleted.append(guid)
        self.delete_reasons.append(reason)
        return ApiResult(204, None)

    def refresh_loads(self, guids):
        return ApiResult(202, {"jobId": "mock", "successful": len(guids), "declined": 0, "failed": 0, "statuses": []})

    def boost_load(self, guid):
        return ApiResult(201, {"loadId": guid, "durationMinutes": 30})

    def update_boost(self, guid, unboosted_at=None):
        return ApiResult(200, {"loadId": guid})

    def search_loads(self, **kw):
        return ApiResult(200, {"pagination": {"totalPages": 1}, "data": list(self.loads.values())})

    def search_fields(self):
        return ApiResult(200, [])
