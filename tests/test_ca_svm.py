"""CA (TODS) SVM — rfc/lastmcrsvm parsing, capture flow, and capability probe.

Response shapes follow the Bluelink Canada app's surround-view calls:
POST rfc/lastmcrsvm returns ``result.svmLocations`` entries carrying
``svmImage`` (base64 JPEG panorama), ``utcTime`` and ``imageSize``;
POST rfc/fndmcrsvm asks the car for a fresh capture.
"""

import base64
import datetime as dt

import pytest

from hyundai_kia_connect_api.exceptions import (
    APIError,
    RequestTimeoutError,
    SafetyAcknowledgmentError,
)
from hyundai_kia_connect_api.KiaUvoApiCA import (
    KiaUvoApiCA,
    parse_svm_response,
)
from hyundai_kia_connect_api.svm import SVM_REDACTED, SVMDetails
from hyundai_kia_connect_api.Token import Token
from hyundai_kia_connect_api.Vehicle import Vehicle


class _FakeResponse:
    def __init__(self, payload, headers=None):
        self._payload = payload
        self.text = str(payload)
        self.headers = headers or {}

    def json(self):
        return self._payload


class _FakeSessions:
    """Routes POSTs by endpoint; a list of payloads is consumed in order."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def post(self, url, headers=None, json=None, data=None):
        path = url.split("/tods/api/", 1)[-1]
        self.calls.append((path, dict(headers or {})))
        route = self.routes[path]
        if callable(route):
            return _FakeResponse(route(path))
        payload = route.pop(0) if isinstance(route, list) else route
        return _FakeResponse(payload)

    def paths(self):
        return [path for path, _ in self.calls]


def _ok(result):
    return {"responseHeader": {"responseCode": 0}, "result": result}


def _err(code, desc="error"):
    return {
        "responseHeader": {"responseCode": 1},
        "error": {"errorCode": code, "errorDesc": desc},
    }


def _make_api(routes):
    api = KiaUvoApiCA.__new__(KiaUvoApiCA)
    api.brand = 2  # BRAND_HYUNDAI
    api.LANGUAGE = "en"
    api.BASE_URL = "mybluelink.ca"
    api.API_URL = "https://mybluelink.ca/tods/api/"
    api.data_timezone = dt.UTC
    api._sessions = _FakeSessions(routes)
    api._hvac_info_climate_ids = set()
    return api


def _make_token():
    return Token(
        username="test-user",
        password="test-pass",
        access_token="Bearer test-token",
        pin="1234",
    )


def _make_vehicle():
    return Vehicle(id="vid-1", VIN="KM8TESTVIN0000001", model="Tucson")


def _location(image: bytes, utc_time, image_size=None, **extra):
    entry = {
        "svmImage": base64.b64encode(image).decode("ascii"),
        "utcTime": utc_time,
    }
    if image_size is not None:
        entry["imageSize"] = image_size
    entry.update(extra)
    return entry


# ---------------------------------------------------------------------------
# parse_svm_response
# ---------------------------------------------------------------------------


def test_parse_svm_response_picks_newest_location():
    image = b"\xff\xd8\xff\xe0fakejpg"
    response = {
        "result": {
            "svmLocations": [
                _location(b"older", "20260623081500", ["4472", "720", "960"]),
                _location(image, "20260623123456", ["4472", "720", "960", "720"]),
            ]
        }
    }

    details = parse_svm_response(response)

    assert isinstance(details, SVMDetails)
    assert details.image_bytes == image
    assert details.captured_at == dt.datetime(2026, 6, 23, 12, 34, 56, tzinfo=dt.UTC)
    assert details.captured_at_raw == "20260623123456"
    assert details.image_size == (4472, 720)
    assert details.image_sizes == (4472, 720, 960, 720)


def test_parse_svm_response_falls_back_to_server_order_without_timestamps():
    response = {
        "result": {
            "svmLocations": [
                _location(b"first", None),
                _location(b"second", "not-a-date"),
            ]
        }
    }
    details = parse_svm_response(response)
    assert details.image_bytes == b"first"
    assert details.captured_at is None


def test_parse_svm_response_skips_entries_without_decodable_image():
    response = {
        "result": {
            "svmLocations": [
                {"svmImage": "", "utcTime": "20260623123456"},
                {"svmImage": "not!!base64!!", "utcTime": "20260623123457"},
                _location(b"good", "20260623000000"),
            ]
        }
    }
    assert parse_svm_response(response).image_bytes == b"good"


def test_parse_svm_response_no_captures_raises():
    with pytest.raises(APIError, match="No SVM captures"):
        parse_svm_response({"result": {"svmLocations": []}})
    with pytest.raises(APIError, match="No SVM captures"):
        parse_svm_response({"result": {}})


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("20260623123456", dt.datetime(2026, 6, 23, 12, 34, 56, tzinfo=dt.UTC)),
        (1715000000000, dt.datetime(2024, 5, 6, 12, 53, 20, tzinfo=dt.UTC)),
        ("2026-06-23T12:34:56Z", dt.datetime(2026, 6, 23, 12, 34, 56, tzinfo=dt.UTC)),
        ("garbage", None),
        (None, None),
    ],
)
def test_parse_svm_response_timestamp_formats(raw, expected):
    response = {"result": {"svmLocations": [_location(b"img", raw)]}}
    details = parse_svm_response(response)
    assert details.captured_at == expected


def test_parse_svm_response_optional_metadata():
    response = {
        "result": {
            "svmLocations": [
                _location(
                    b"img",
                    "20260623123456",
                    ["4472", "720", "960", "720"],
                    coord={"lat": "45.1", "lon": "-75.7"},
                    head="126",
                    speed={"value": "0", "unit": "0"},
                    doorOpen={"frontLeft": "0", "frontRight": "1"},
                    trunkOpen="false",
                    validAngleofView=[1.5, 2.5],
                )
            ]
        }
    }
    details = parse_svm_response(response)

    assert details.latitude == 45.1
    assert details.longitude == -75.7
    assert details.heading == 126
    assert details.speed == (0.0, "0")
    assert details.door_open == {
        "frontLeft": False,
        "frontRight": True,
        "backLeft": None,
        "backRight": None,
    }
    assert details.trunk_open is False
    assert details.valid_angle_of_view == (1.5, 2.5)
    # The image is redacted from the retained metadata; coordinates stay.
    assert details.raw_metadata["svmImage"] == SVM_REDACTED
    assert details.raw_metadata["coord"]["lat"] == "45.1"


# ---------------------------------------------------------------------------
# get_svm_details
# ---------------------------------------------------------------------------


def test_get_svm_details_posts_vehicle_scoped_request():
    api = _make_api(
        {"rfc/lastmcrsvm": _ok({"svmLocations": [_location(b"img", "20260623123456")]})}
    )
    details = api.get_svm_details(_make_token(), _make_vehicle())

    assert details.image_bytes == b"img"
    path, headers = api.sessions.calls[0]
    assert path == "rfc/lastmcrsvm"
    assert headers["accessToken"] == "Bearer test-token"
    assert headers["vehicleId"] == "vid-1"


def test_get_svm_details_propagates_server_error():
    api = _make_api({"rfc/lastmcrsvm": _err("1234", "SVM not available")})
    with pytest.raises(APIError, match="SVM not available"):
        api.get_svm_details(_make_token(), _make_vehicle())


# ---------------------------------------------------------------------------
# request_svm_capture
# ---------------------------------------------------------------------------


def _capture_api(before, after, trigger=None):
    """lastmcrsvm returns `before` on the baseline call, then `after`."""
    state = {"n": 0}

    def lastmcrsvm(path):
        state["n"] += 1
        return _ok({"svmLocations": before if state["n"] == 1 else after})

    return _make_api(
        {
            "rfc/lastmcrsvm": lastmcrsvm,
            "vrfypin": _ok({"pAuth": "pa-token"}),
            "rfc/fndmcrsvm": trigger if trigger is not None else _ok({"tid": "t-1"}),
        }
    )


def test_request_svm_capture_requires_acknowledgment():
    api = _capture_api([], [])
    with pytest.raises(SafetyAcknowledgmentError):
        api.request_svm_capture(_make_token(), _make_vehicle())
    assert api.sessions.calls == []


def test_request_svm_capture_verifies_pin_then_triggers(monkeypatch):
    monkeypatch.setattr(
        "hyundai_kia_connect_api.KiaUvoApiCA.time.sleep", lambda s: None
    )
    api = _capture_api(
        before=[_location(b"old", "20260623080000")],
        after=[_location(b"new", "20260623090000")],
    )

    details = api.request_svm_capture(
        _make_token(), _make_vehicle(), acknowledged_warning=True
    )

    assert details.image_bytes == b"new"
    assert api.sessions.paths()[:3] == [
        "rfc/lastmcrsvm",
        "vrfypin",
        "rfc/fndmcrsvm",
    ]


def test_request_svm_capture_polls_until_fresh(monkeypatch):
    monkeypatch.setattr(
        "hyundai_kia_connect_api.KiaUvoApiCA.time.sleep", lambda s: None
    )
    state = {"n": 0}
    stale = [
        {"svmImage": base64.b64encode(b"old").decode(), "utcTime": "20260623080000"}
    ]
    fresh = [
        {"svmImage": base64.b64encode(b"new").decode(), "utcTime": "20260623090000"}
    ]

    def lastmcrsvm(path):
        state["n"] += 1
        # baseline, two stale polls, then the fresh capture
        return _ok({"svmLocations": fresh if state["n"] > 3 else stale})

    api = _make_api(
        {
            "rfc/lastmcrsvm": lastmcrsvm,
            "vrfypin": _ok({"pAuth": "pa-token"}),
            "rfc/fndmcrsvm": _ok({"tid": "t-1"}),
        }
    )
    details = api.request_svm_capture(
        _make_token(), _make_vehicle(), acknowledged_warning=True
    )
    assert details.image_bytes == b"new"
    assert state["n"] == 4


def test_request_svm_capture_timeout(monkeypatch):
    monkeypatch.setattr(
        "hyundai_kia_connect_api.KiaUvoApiCA.time.sleep", lambda s: None
    )
    same = [_location(b"old", "20260623080000")]
    api = _capture_api(before=same, after=same)

    with pytest.raises(RequestTimeoutError):
        api.request_svm_capture(
            _make_token(), _make_vehicle(), acknowledged_warning=True
        )


def test_request_svm_capture_without_baseline_accepts_first_capture(monkeypatch):
    monkeypatch.setattr(
        "hyundai_kia_connect_api.KiaUvoApiCA.time.sleep", lambda s: None
    )
    state = {"n": 0}

    def lastmcrsvm(path):
        state["n"] += 1
        # No capture before the trigger (the baseline read errors); the first
        # poll after it succeeds.
        if state["n"] == 1:
            return _err("9999", "No captures")
        return _ok({"svmLocations": [_location(b"new", "20260623090000")]})

    api = _make_api(
        {
            "rfc/lastmcrsvm": lastmcrsvm,
            "vrfypin": _ok({"pAuth": "pa-token"}),
            "rfc/fndmcrsvm": _ok({"tid": "t-1"}),
        }
    )
    details = api.request_svm_capture(
        _make_token(), _make_vehicle(), acknowledged_warning=True
    )
    assert details.image_bytes == b"new"


def test_request_svm_capture_surfaces_trigger_error(monkeypatch):
    monkeypatch.setattr(
        "hyundai_kia_connect_api.KiaUvoApiCA.time.sleep", lambda s: None
    )
    api = _capture_api(
        before=[_location(b"old", "20260623080000")],
        after=[_location(b"old", "20260623080000")],
        trigger=_err("5555", "Capture already pending"),
    )
    with pytest.raises(APIError, match="Capture already pending"):
        api.request_svm_capture(
            _make_token(), _make_vehicle(), acknowledged_warning=True
        )


# ---------------------------------------------------------------------------
# capability probe
# ---------------------------------------------------------------------------

_SVM_FEATURES = {
    "featuresModel": {
        "features": [
            {"features": [{"featureName": "Hvac"}, {"featureName": "ParkingSvm"}]}
        ]
    }
}


def test_has_svm_feature_true():
    api = _make_api({"sltvhcl": _ok(_SVM_FEATURES)})
    assert api._has_svm_feature(_make_token(), _make_vehicle()) is True
    assert api.sessions.paths() == ["sltvhcl"]


def test_has_svm_feature_false_when_flag_missing():
    api = _make_api(
        {"sltvhcl": _ok({"featuresModel": {"features": [{"features": []}]}})}
    )
    assert api._has_svm_feature(_make_token(), _make_vehicle()) is False


def test_has_svm_feature_false_on_server_error():
    api = _make_api({"sltvhcl": _err("7602", "Access token deleted")})
    assert api._has_svm_feature(_make_token(), _make_vehicle()) is False


def test_has_svm_feature_false_on_request_failure():
    api = _make_api(
        {"sltvhcl": lambda path: (_ for _ in ()).throw(OSError("connection reset"))}
    )
    assert api._has_svm_feature(_make_token(), _make_vehicle()) is False


_VHCLST = {
    "vehicles": [
        {
            "vehicleId": "vid-1",
            "nickName": "Tucson",
            "modelName": "TUCSON",
            "modelYear": "2026",
            "vin": "KM8TESTVIN0000001",
            "fuelKindCode": "P",
            "dtcCount": 0,
            "genType": "G3",
        }
    ]
}


def test_get_vehicles_stamps_svm_capability_from_feature_list():
    api = _make_api({"vhcllst": _ok(_VHCLST), "sltvhcl": _ok(_SVM_FEATURES)})
    vehicles = api.get_vehicles(_make_token())
    assert vehicles[0].supports.svm is True


def test_get_vehicles_leaves_svm_off_when_probe_fails():
    api = _make_api({"vhcllst": _ok(_VHCLST), "sltvhcl": _err("9999", "boom")})
    vehicles = api.get_vehicles(_make_token())
    assert vehicles[0].supports.svm is False
